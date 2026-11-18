# Standard setup and handover

Use **one project environment, .venv**, for the CLI, GUI and every integrated
component. Project source stays in **src/synthdfbench**; **.runtime** supplies the
base interpreter. Saved experiments and results live outside either environment.

The supported Windows x86-64 recipe uses **Astral CPython 3.12.14**, installed
with **uv 0.13.7**. The selected build has SQLite **3.53.1**, DBSTAT and
serialize/deserialize. Check actual capabilities on every machine. Python 3.11+
remains supported for basic operation, but a version number alone does not
establish these SQLite features.

## 1. Obtain the source

Clone the private repository after receiving access, or use the existing
checkout. Run subsequent commands from the folder containing pyproject.toml.

~~~powershell
git clone https://github.com/Paveness/SynthDFBench.git
cd SynthDFBench
~~~

**Purpose:** use the shared source and create your own environment. Prefer a
short clone path, for example D:\Projects\SynthDFBench: some Windows tooling
cannot create very long package paths. Keep separate backups of generated studies,
which are excluded from Git.

## 2. Obtain the capable base interpreter

If .runtime already contains the selected interpreter, keep it and proceed to
step 3. On a fresh machine, use PowerShell:

~~~powershell
python -m venv .runtime\bootstrap
.runtime\bootstrap\Scripts\python.exe -m pip install --disable-pip-version-check uv==0.13.7
.runtime\bootstrap\Scripts\uv.exe python install 3.12.14 --no-bin --no-registry --install-dir .runtime\python --cache-dir .runtime\uv-cache --no-config
~~~

**Purpose:** obtain the base without replacing system Python. The bootstrap
under .runtime is only an isolated setup tool; the project itself runs in .venv.
The flags avoid changing command aliases and the Windows Python registry.
Keep .runtime in place because .venv depends on its base interpreter.

uv obtains managed CPython from Astral's python-build-standalone project; see the
[official Python installation guide](https://docs.astral.sh/uv/guides/install-python/).
An internet connection is required for first downloads and dependency installation.

## 3. Install the standard project environment

This is the editable source installation. For a non-editable installation, use
the [wheel instructions](user-manual.md#install-a-wheel-instead) in a fresh
checkout and keep using its `.venv`.

~~~powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\setup.ps1 -PythonExe ".runtime\python\cpython-3.12.14-windows-x86_64-none\python.exe" -RequireDbstat
~~~

**Purpose:** create **.venv**, install constrained dev/member3 dependencies
normally, and check the actual SQLite capabilities. The execution-policy option
applies to this one PowerShell process. Setup's default destination is .venv.
An explicit -Environment argument is available for deliberate isolated checks.

If this machine's migration is already complete, running the same command again
with the same base reuses the valid environment. Setup preserves and refuses a
nonempty unusable destination, a different base interpreter, a source/evidence
destination or a path through a junction. It never silently replaces an old
incompatible .venv.

For an old incompatible installation, close its project dashboard normally with
Ctrl+C and deliberately back up the environment before rebuilding .venv at its
original path. Retain verified backup locations and a restoration record. Moved
virtual environments are backups for restoring their original paths; they are
not runnable installations at arbitrary new paths. Create the new .venv with
the selected base, rather than renaming another environment into place. A failed
migration must preserve diagnostics and restore the original environment.

Environment migration does not require moving or rewriting cases, experiments,
results or smoke checks. Keep original manifests, runtime metadata and exports
unchanged. The .venv and .runtime folders are ignored by Git and are recreated
after cloning.

## 4. Confirm the executing environment

~~~powershell
.venv\Scripts\python.exe -m synthdfbench doctor --require-dbstat
~~~

**Purpose:** check python_executable, framework_source, dependency versions and
actual DBSTAT/serialize/deserialize tests. Look for **ready: true**, the selected
Python/SQLite versions and the expected package location. An editable install
uses the checkout's source. A wheel install uses `.venv/Lib/site-packages`.
Required mode fails with an
explanation when a capability is missing. A missing Sleuth Kit command on PATH
can still be supplied from a separate tools folder.

Activation is optional. In Command Prompt, this makes ordinary python commands
use the same standard environment:

~~~cmd
.venv\Scripts\activate
python -m synthdfbench doctor --require-dbstat
~~~

An already-open terminal may retain an old activation prompt after migration.
Open a fresh terminal and activate .venv, or use its explicit python.exe path.

## 5. Open the normal GUI and test Member 3

~~~powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\dashboard.ps1
~~~

Or run the same application directly:

~~~powershell
.venv\Scripts\python.exe -m synthdfbench dashboard
~~~

**Purpose:** launch the existing dashboard using **.venv**. The helper no longer
selects a second project environment automatically. Keep its terminal open.
Normal GUI work uses the project's **experiments/** and **results/** folders.
Follow [Member 3 GUI testing](member3-gui-testing.md) to generate and inspect
matching controls and damaged cases with the standalone database operators.
The registered database/WAL exercise has its own [walkthrough](sqlite-wal.md).

Existing **smoke/FRIEND-CHECK-001** remains a separate automatic workflow check;
its studies and observations are preserved. It is not a second application or
a required destination for normal GUI experiments.

## 6. Run automated checks when needed

~~~powershell
.venv\Scripts\python.exe -B -m pytest tests -q -p no:cacheprovider
.venv\Scripts\python.exe -B -m pytest src\synthdfbench\contrib\member3\test_scripts -q -p no:cacheprovider
~~~

**Purpose:** verify component behavior and integration. Inspect platform skips,
such as unavailable Windows symbolic-link privileges. A skipped DBSTAT test must
not replace a capable-runtime check.

For a separate automatic end-to-end study, use a fresh output folder:

~~~powershell
.venv\Scripts\python.exe scripts\smoke.py --output-dir smoke\handover-001 --image-builder fat16-image --seeds 11 22 --records 25 --severities 0.5
~~~

This executes the ordinary Python SQLite extractor on synthetic artifacts,
records actual outcomes and writes reports. Read [the smoke guide](smoke-test.md).
Verify image packaging separately with [Sleuth Kit](fat16-image.md#independent-sleuth-kit-verification),
then perform a manual Autopsy experiment when evaluating Autopsy.

For the bounded **Member 5 study**, first complete the installation and smoke
check above. Install the plotting dependency into your chosen environment, then
prepare the study inputs:

~~~powershell
.venv\Scripts\python.exe -m pip install -c constraints.txt 'matplotlib>=3.9,<4'
.venv\Scripts\python.exe scripts\run_member5_study.py --prepare-only
~~~

This creates inputs without claiming tool results. The external methods use
separately installed **Autopsy 4.23.1** and **Sleuth Kit 4.15.0**; their downloaded
program folders are excluded from Git. Follow [the companion study steps](member5-companion-study.md)
to run the image/SQLite method and load the native case, [record actual Autopsy
observations](member5-autopsy-recording.md), then [generate the consolidated
analysis](member5-analysis.md). The [study protocol](member5-study-protocol.md)
defines the selected cases, scoring targets and interpretation limits.

## 7. Verify a handover and publish deliberately

Use a fresh source directory and normally installed environment for handover
checks. Confirm that doctor's framework_source belongs to that installation;
checking an installed wheel from outside its source directory catches missing
package files. Exclude local environments, data, secrets and agent task files.

A snapshot containing uncommitted changes is not the remote clone. After
reviewing and committing/pushing the intended files, inspect GitHub Actions for
that exact commit. Local results do not establish a future remote CI result.

Back up studies separately from Git. Record the actual recipe, runtime and source
revision in the final study. Reproduction checks actual evidence hashes within
the supported setup; cross-platform byte equality is not promised.
