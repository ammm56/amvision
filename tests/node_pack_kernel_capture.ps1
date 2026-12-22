# 独立的 Windows 管理员终端运行。只采集本次首窗，不以管理员权限执行项目 Python。
[CmdletBinding()]
param(
    [Parameter(Mandatory)]
    [ValidatePattern('^[A-Za-z0-9_-]{1,48}$')]
    [string]$Name,
    [switch]$Memory
)

$ErrorActionPreference = 'Stop'
$tool = Join-Path ${env:ProgramFiles(x86)} 'Windows Kits\10\Windows Performance Toolkit\xperf.exe'
if (!(Test-Path -LiteralPath $tool -PathType Leaf)) { throw 'Windows Performance Toolkit required' }
$root = Get-Item -LiteralPath (Join-Path (Split-Path $PSScriptRoot -Parent) '.tmp')
if (!$root.PSIsContainer -or ($root.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
    throw 'Expected a local .tmp directory'
}
$prefix = Join-Path $root.FullName "camera-$Name"
foreach ($suffix in 'waiting','begin','active','error','end','stopped','etl') {
    if (Test-Path -LiteralPath "$prefix.$suffix") { throw 'Use a new capture name' }
}
function Write-TraceSignal([string]$Suffix) {
    # 只创建新文件，禁止改写已有路径。握手发生在固定调用计划之外。
    $signal = [IO.File]::Open("$prefix.$Suffix", 'CreateNew', 'Write', 'None')
    $signal.Dispose()
}

Write-TraceSignal 'waiting'
Write-Output "AMVAR_TEST_ETW_PREFIX=$prefix"
$deadline = [datetime]::UtcNow.AddMinutes(5)
while (!(Test-Path -LiteralPath "$prefix.begin" -PathType Leaf)) {
    if ([datetime]::UtcNow -gt $deadline) { throw 'Timed out waiting for first window' }
    Start-Sleep -Milliseconds 250
}
if (Test-Path -LiteralPath "$prefix.etl") { throw 'Trace file exists' }
# 文件事件可能包含整机路径，原始 ETL 仅供现场临时解析。
$events = if ($Memory) { 'CSWITCH+DISPATCHER+DISK_IO+DISK_IO_INIT+HARD_FAULTS' } else { 'CSWITCH+DISPATCHER+DISK_IO+DISK_IO_INIT+FILE_IO+FILE_IO_INIT' }
& $tool -on $events -f "$prefix.etl" -MaxFile 320 -FileMode Circular -BufferSize 128 -MinBuffers 128 -MaxBuffers 512
if ($LASTEXITCODE -ne 0) {
    Write-TraceSignal 'error'
    throw 'Could not start kernel trace'
}
try {
    Write-TraceSignal 'active'
    $limit = [datetime]::UtcNow.AddSeconds(12)
    while ([datetime]::UtcNow -lt $limit -and !(Test-Path -LiteralPath "$prefix.end")) {
        Start-Sleep -Milliseconds 100
    }
} finally {
    & $tool -stop
    if ($LASTEXITCODE -ne 0) { throw 'Check xperf session status' }
    Write-TraceSignal 'stopped'
}
