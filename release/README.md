# SynthDFBench 0.1.0 release

The [wheel](synthdfbench-0.1.0-py3-none-any.whl) is the Python package that
installs the SynthDFBench command-line tool and local dashboard.
[SHA256SUMS](SHA256SUMS) contains the fingerprint you can use to verify that
your copy of the wheel matches the one in this folder.

## First installation

Follow the Windows setup guide to create the project's Python environment,
verify the wheel, install it, and check that SQLite is ready to run the
experiments. [Windows setup guide](../README.md#install)

## Updating an earlier 0.1.0 installation

The original 0.1.0 wheel was built from [commit `c939dac`](https://github.com/Paveness/SynthDFBench/commit/c939dac77380a0889e4ae2ff151df19adaf9bb47).
The updated wheel has the same filename and version, so use its checksum to
identify the build. Follow the [wheel verification steps](../docs/user-manual.md#install-a-wheel-instead)
before reinstalling it.

Close any running dashboard. From the project root, run these commands in
PowerShell to replace the package in your existing `.venv` and check the installation.

```powershell
.\.venv\Scripts\python.exe -m pip install --force-reinstall --no-deps .\release\synthdfbench-0.1.0-py3-none-any.whl
.\.venv\Scripts\python.exe -m synthdfbench doctor --require-dbstat
```

When the check reports `ready: true`, you can [open the dashboard](../docs/user-manual.md#check-the-environment-and-open-the-dashboard).
