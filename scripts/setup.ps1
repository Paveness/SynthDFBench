param(
    [string]$PythonExe = "python",
    [string]$Environment = ".venv",
    [switch]$RequireDbstat,
    [switch]$Test
)
$ErrorActionPreference = "Stop"
$taskProject = Split-Path -Parent $PSScriptRoot
Push-Location -LiteralPath $taskProject
try {
    & $PythonExe -c 'import sys; assert sys.version_info >= (3, 11), "Python 3.11 or newer is required"'
    if ($LASTEXITCODE -ne 0) { throw "Python preflight failed" }
    $taskPython = Join-Path $Environment 'Scripts\python.exe'
    if (Test-Path -LiteralPath $taskPython) {
        # Re-running venv tries to replace a running python.exe on Windows.
        # Reuse the existing environment only when its base interpreter agrees.
        $taskExpectedBase = & $PythonExe -c 'import os,sys; print(os.path.normcase(os.path.realpath(sys._base_executable)))'
        if ($LASTEXITCODE -ne 0) { throw "Cannot identify requested Python runtime" }
        $taskActualBase = & $taskPython -c 'import os,sys; print(os.path.normcase(os.path.realpath(sys._base_executable)))'
        if ($LASTEXITCODE -ne 0) { throw "Existing environment is unusable; choose a new -Environment" }
        if ($taskExpectedBase -ne $taskActualBase) { throw "Existing environment uses another Python runtime; choose a new -Environment" }
    } else {
        & $PythonExe -m venv $Environment
        if ($LASTEXITCODE -ne 0) { throw "Virtual environment creation failed" }
    }
    & $taskPython -m pip install -c constraints.txt -e '.[dev,member3]'
    if ($LASTEXITCODE -ne 0) { throw "Dependency installation failed" }
    $taskDoctor = @('-m', 'synthdfbench', 'doctor')
    if ($RequireDbstat) { $taskDoctor += '--require-dbstat' }
    & $taskPython @taskDoctor
    if ($LASTEXITCODE -ne 0) { throw "Runtime preflight failed; see doctor output" }
    if ($Test) {
        & $taskPython -m pytest tests -q
        if ($LASTEXITCODE -ne 0) { throw "Framework tests failed" }
        if ($RequireDbstat) {
            & $taskPython -m pytest src/synthdfbench/contrib/member3/test_scripts -q
            if ($LASTEXITCODE -ne 0) { throw "Contributed mutation tests failed" }
        }
    }
    Write-Host "Ready. Start the dashboard: $taskPython -m synthdfbench dashboard"
} finally {
    Pop-Location
}
