param([string]$Environment = "", [int]$Port = 0)
$ErrorActionPreference = "Stop"
$taskProject = Split-Path -Parent $PSScriptRoot
if (-not $Environment) {
    $Environment = if (Test-Path -LiteralPath (Join-Path $taskProject '.venv-dbstat\Scripts\python.exe')) { '.venv-dbstat' } else { '.venv' }
}
$taskPython = Join-Path $taskProject (Join-Path $Environment 'Scripts\python.exe')
if (-not (Test-Path -LiteralPath $taskPython)) { throw "Run scripts/setup.ps1 first; environment not found: $taskPython" }
Push-Location -LiteralPath $taskProject
try {
    & $taskPython -m synthdfbench dashboard --project-dir $taskProject --port $Port
    if ($LASTEXITCODE -ne 0) { throw "Dashboard stopped with an error" }
} finally {
    Pop-Location
}
