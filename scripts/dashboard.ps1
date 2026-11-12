param([string]$Environment = ".venv", [int]$Port = 0)
$ErrorActionPreference = "Stop"
$taskProject = Split-Path -Parent $PSScriptRoot
$taskEnvironmentRoot = if ([IO.Path]::IsPathRooted($Environment)) { $Environment } else { Join-Path $taskProject $Environment }
$taskPython = Join-Path $taskEnvironmentRoot 'Scripts\python.exe'
if (-not (Test-Path -LiteralPath $taskPython)) { throw "Run scripts/setup.ps1 first; environment not found: $taskPython" }
Push-Location -LiteralPath $taskProject
try {
    & $taskPython -m synthdfbench dashboard --project-dir $taskProject --port $Port
    if ($LASTEXITCODE -ne 0) { throw "Dashboard stopped with an error" }
} finally {
    Pop-Location
}
