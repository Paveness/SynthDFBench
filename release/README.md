# SynthDFBench 0.1.0 installable package

Download [synthdfbench-0.1.0-py3-none-any.whl](synthdfbench-0.1.0-py3-none-any.whl) or use the copy in your checkout. Follow the [Windows installation steps](../docs/user-manual.md#install-a-wheel-instead) to verify the SHA-256 digest in [SHA256SUMS](SHA256SUMS), install the wheel and check SQLite capabilities. Keep the checkout for configuration examples, scripts and documentation.

The wheel was built from [source commit `3f41091`](https://github.com/Paveness/SynthDFBench/commit/3f410918adb8c62ab3dfe29ade3f9b46928ca6d1). It contains the Python application and local dashboard assets. Installation needs a supported Python runtime and project dependencies. Positive page overwrite and the full WAL-damage workflow require SQLite DBSTAT and serialization support. Autopsy and The Sleuth Kit are installed separately for external forensic workflows.

Use a short checkout and output path for Windows experiments and WAL replay, such as `C:\sdf`. Check the installed runtime with `python -m synthdfbench doctor --require-dbstat`.

Verification covered a fresh non-editable installation on Windows with CPython 3.12.14 and SQLite 3.53.1, dependency checks, FAT16 and Chrome visits smoke workflows, and scored WAL generation, validation and byte-checked reproduction.
