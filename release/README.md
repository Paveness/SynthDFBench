# SynthDFBench 0.1.0 installable package

Use [synthdfbench-0.1.0-py3-none-any.whl](synthdfbench-0.1.0-py3-none-any.whl)
with the matching digest in [SHA256SUMS](SHA256SUMS). Follow the
[wheel installation instructions](../docs/user-manual.md#install-a-wheel-instead)
to verify the file, install the dependencies and check SQLite capabilities.
Keep the checkout for configuration examples, scripts and documentation.

This wheel was built from an exact Git archive export of functional source
commit [`c939dac77380a0889e4ae2ff151df19adaf9bb47`](https://github.com/Paveness/SynthDFBench/commit/c939dac77380a0889e4ae2ff151df19adaf9bb47).
It includes the Python application, dashboard assets, multi-seed batch generation
and the derived SQLite experiment catalog. Subsequent packaging/documentation
commits do not change that build provenance.

Use Python 3.11 or newer. The documented Windows setup uses the capable CPython
3.12.14 build; positive page overwrite and full WAL workflows require working
DBSTAT and serialize/deserialize capabilities. Run `python -m synthdfbench doctor
--require-dbstat` after installation. The `analysis` extra installs Matplotlib
for severity figures. Autopsy and The Sleuth Kit are separate external tools.

The dated Member 5 archive and its handover wheels remain frozen historical
evidence with their original checksums. Use this folder's wheel/checksum pair
for the application described by this checkout. After extracting that study,
[verify its restored records](../docs/user-manual.md#restore-the-completed-study)
using the current checkout's verifier and the extracted project root.
