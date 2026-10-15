# Member 4 setup and component checks

This directory contains the standalone Member 4 image-building, case-packaging,
and reproduction component developed before integration with the shared framework.
It has its own environment, inputs, output directories, manifests, and tests.

From the repository root on Windows, run:

    .\tools\member4\setup_member4.cmd

Python 3.10 or newer must already be installed. You can also run the Python
entry point, including on other operating systems:

    python tools/member4/bootstrap_member4.py

The script prepares an environment inside this directory, runs the 18 component
and setup tests, builds a bundled two-record SQLite baseline, verifies the case,
and rebuilds an identical image. No extra Python packages or existing generated
datasets are required. A healthy environment and existing identical case are
reused; each run gets a new reproduction destination and report.

Outputs remain here:

    tools/member4/.venv-member4/
    tools/member4/cases/
    tools/member4/work/member4_setup/

The local .gitignore excludes these outputs and broken-environment backups.
The original files in src/, tests/, schemas/, and the repository's main virtual
environment are not changed by this component's setup.

The new Member 4 GitHub Actions workflow runs the same checks for pull requests
affecting this directory. It uses a GitHub-hosted Windows runner, a read-only
repository token, pinned action commits, and no retained Git credentials.
It does not push, merge, or require repository secrets. A manual run is also
available once the workflow is present on the default branch.

The main framework's existing test workflow continues to run independently.
Review its outcome separately from the Member 4 component checks.

See [setup options](docs/SETUP.md) and
[the integration boundary](docs/INTEGRATION_BOUNDARY.md).
