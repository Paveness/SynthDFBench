param(
    [string]$PythonExe = "python",
    [string]$Environment = ".venv",
    [switch]$RequireDbstat,
    [switch]$Test
)
$ErrorActionPreference = "Stop"
$taskProject = [IO.Path]::GetFullPath((Split-Path -Parent $PSScriptRoot))
if ([string]::IsNullOrWhiteSpace($Environment)) { throw "Choose a dedicated virtual-environment directory" }
$taskEnvironmentRoot = if ([IO.Path]::IsPathRooted($Environment)) {
    [IO.Path]::GetFullPath($Environment)
} else {
    [IO.Path]::GetFullPath((Join-Path $taskProject $Environment))
}
$taskEnvironmentRoot = $taskEnvironmentRoot.TrimEnd([char[]]'\/')
$taskProjectPrefix = $taskProject.TrimEnd([char[]]'\/') + [IO.Path]::DirectorySeparatorChar
$taskEnvironmentPrefix = $taskEnvironmentRoot + [IO.Path]::DirectorySeparatorChar
if ($taskEnvironmentRoot -eq $taskProject -or $taskProject.StartsWith($taskEnvironmentPrefix, [StringComparison]::OrdinalIgnoreCase)) {
    throw "The environment must not replace the project or one of its ancestors"
}
if ($taskEnvironmentRoot.StartsWith($taskProjectPrefix, [StringComparison]::OrdinalIgnoreCase)) {
    $taskTopDirectory = $taskEnvironmentRoot.Substring($taskProjectPrefix.Length).Split([char[]]'\/')[0]
    if ($taskTopDirectory -in @('.git', 'src', 'tests', 'docs', 'examples', 'schemas', 'cases', 'experiments', 'results', 'state')) {
        throw "Choose a dedicated virtual-environment directory outside source and evidence folders"
    }
}
$taskCursor = $taskEnvironmentRoot
while ($taskCursor) {
    if (Test-Path -LiteralPath $taskCursor) {
        if ((Get-Item -LiteralPath $taskCursor -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) {
            throw "Virtual-environment paths must not traverse a symlink or junction"
        }
    }
    $taskParent = Split-Path -Parent $taskCursor
    if ($taskParent -eq $taskCursor) { break }
    $taskCursor = $taskParent
}
Push-Location -LiteralPath $taskProject
try {
    & $PythonExe -c "import sys; assert sys.version_info >= (3, 11), 'Python 3.11 or newer is required'"
    if ($LASTEXITCODE -ne 0) { throw "Python preflight failed" }
    $taskExpectedBase = & $PythonExe -c 'import os,sys; print(os.path.normcase(os.path.realpath(sys._base_executable)))'
    if ($LASTEXITCODE -ne 0) { throw "Cannot identify requested Python runtime" }
    $taskPython = Join-Path $taskEnvironmentRoot 'Scripts\python.exe'
    if (Test-Path -LiteralPath $taskEnvironmentRoot) {
        if (-not (Test-Path -LiteralPath $taskEnvironmentRoot -PathType Container)) { throw "Environment destination is not a directory" }
        $taskExisting = @(Get-ChildItem -LiteralPath $taskEnvironmentRoot -Force)
        if ($taskExisting.Count -gt 0) {
            if (-not (Test-Path -LiteralPath (Join-Path $taskEnvironmentRoot 'pyvenv.cfg')) -or -not (Test-Path -LiteralPath $taskPython -PathType Leaf)) {
                throw "Existing environment destination is nonempty and unusable; choose a new -Environment"
            }
            $taskInfoJson = & $taskPython -c 'import json,os,sys; print(json.dumps(dict(base=os.path.normcase(os.path.realpath(sys._base_executable)),prefix=os.path.normcase(os.path.realpath(sys.prefix)),is_venv=sys.prefix != sys.base_prefix)))'
            if ($LASTEXITCODE -ne 0) { throw "Existing environment is unusable; choose a new -Environment" }
            $taskInfo = $taskInfoJson | ConvertFrom-Json
            $taskExpectedPrefix = & $PythonExe -c 'import os,sys; print(os.path.normcase(os.path.realpath(sys.argv[1])))' $taskEnvironmentRoot
            if ($LASTEXITCODE -ne 0) { throw "Cannot verify environment path" }
            if (-not $taskInfo.is_venv -or $taskInfo.prefix -ne $taskExpectedPrefix -or $taskInfo.base -ne $taskExpectedBase) {
                throw "Existing environment uses another runtime or location; choose a new -Environment"
            }
        } else {
            & $PythonExe -m venv $taskEnvironmentRoot
            if ($LASTEXITCODE -ne 0) { throw "Virtual environment creation failed" }
        }
    } else {
        & $PythonExe -m venv $taskEnvironmentRoot
        if ($LASTEXITCODE -ne 0) { throw "Virtual environment creation failed" }
    }
    & $taskPython -m pip install --disable-pip-version-check -c constraints.txt -e '.[dev,member3]'
    if ($LASTEXITCODE -ne 0) { throw "Dependency installation failed" }
    $taskDoctor = @('-B', '-m', 'synthdfbench', 'doctor')
    if ($RequireDbstat) { $taskDoctor += '--require-dbstat' }
    & $taskPython @taskDoctor
    if ($LASTEXITCODE -ne 0) { throw "Runtime preflight failed; see doctor output" }
    if ($Test) {
        & $taskPython -B -m pytest tests -q -p no:cacheprovider
        if ($LASTEXITCODE -ne 0) { throw "Framework tests failed" }
        if ($RequireDbstat) {
            & $taskPython -B -m pytest src/synthdfbench/contrib/member3/test_scripts -q -p no:cacheprovider
            if ($LASTEXITCODE -ne 0) { throw "Contributed mutation tests failed" }
        }
    }
    Write-Host "Ready. Start the dashboard: $taskPython -m synthdfbench dashboard"
} finally {
    Pop-Location
}
