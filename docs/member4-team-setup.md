# SynthDFBench Member 4 team setup guide

This guide helps teammates get the Member 4 code from the private GitHub
repository, create their own local environment, and run the automated checks.
Use a separate checkout so your existing project folder and unfinished work
remain in place.

GitHub stores the source code and runs automated checks. Running the setup
command creates the development environment on your computer.

## Current branch

As of 16 October 2026, the setup is on the **member4/isolated-setup** branch in
[draft pull request 1](https://github.com/Paveness/SynthDFBench/pull/1).
It has not been merged into main. Use the branch-specific instructions below.

This sets up the standalone Member 4 component. Its integration with the shared
framework is a separate change. Follow the repository's main README when you
need the full application and its dependencies.

## 1 Prepare your computer

You need:

- Access to [Paveness/SynthDFBench](https://github.com/Paveness/SynthDFBench).
  Accept your repository invitation and sign in with the invited GitHub account.
- [Git for Windows](https://git-scm.com/downloads/win).
- [Python for Windows](https://www.python.org/downloads/windows/).
  Python 3.12 matches the Member 4 GitHub test configuration. The standalone
  component supports Python 3.10 or newer.
- PowerShell or Windows Terminal.

Check Git and Python in a new terminal:

    git --version
    py -3 --version

If the py command is unavailable, try:

    python --version

The setup launcher searches for a working Python installation automatically.
Member 4 uses the Python standard library, so its setup does not download
additional Python packages. It also does not install the shared application's
dependencies, Faker, Autopsy, or 7-Zip.

## 2 Clone a separate copy

Open PowerShell in the parent folder where you want to keep the project.
Run these commands one at a time:

    git clone --branch member4/isolated-setup https://github.com/Paveness/SynthDFBench.git SynthDFBench-member4
    cd .\SynthDFBench-member4

Git may ask you to authenticate for access to this private repository. Use your
normal GitHub sign-in method. Keep credentials out of the repository URL and
shared command history.

The destination is a new folder named SynthDFBench-member4. If that folder
already exists, use your existing Member 4 copy or choose a different destination
name and change the cd command to match. Keep your other project copies in place.

Confirm that you are on the intended branch and that the setup file exists:

    git branch --show-current
    Test-Path .\tools\member4\setup_member4.cmd

Expected results:

    member4/isolated-setup
    True

See [GitHub's cloning instructions](https://docs.github.com/en/repositories/creating-and-managing-repositories/cloning-a-repository)
if you need help with repository access or authentication.

## 3 Run the setup

From the SynthDFBench-member4 repository root, run:

    .\tools\member4\setup_member4.cmd

No virtual-environment activation or PowerShell execution-policy change is
needed.

The script automatically:

1. Checks or creates the local environment inside tools/member4.
2. Preserves an unusable copied environment under a unique backup name before
   creating its replacement.
3. Runs the 18 Member 4 component and setup tests.
4. Creates a small, bundled two-record SQLite baseline.
5. Checks its SQLite integrity and semantic ground-truth records.
6. Builds the forensic image and case package, then verifies the hashes.
7. Rebuilds the image in a fresh destination and compares the package.
8. Saves the result and logs.

The baseline is an uncorrupted setup fixture. It demonstrates image construction
and reproduction from archived artifacts. It is not a realistic corruption
experiment or proof of forensic-tool recovery accuracy.

## 4 Confirm the result

A successful default run prints:

    Ran 18 tests
    OK
    ...
    "byte_identical": true
    ...
    Member 4 setup completed successfully.

The optional independent FAT extraction test uses 7-Zip. If 7-Zip is absent,
one test is skipped and unittest reports OK with a skipped count. The report
records that skip.

Read the latest report from the repository root:

    Get-Content .\tools\member4\work\member4_setup\latest.json

For a shorter view in PowerShell:

    $report = Get-Content .\tools\member4\work\member4_setup\latest.json -Raw | ConvertFrom-Json
    $report.status
    $report.steps
    $report.demo.byte_identical

For the default run, expect status success, passed environment/tests/demo
steps, and True for byte_identical. Options that skip stages are recorded as
skipped instead.

## 5 Find the generated files

All paths below are relative to the repository root.

| Location | Contents |
|---|---|
| tools/member4/.venv-member4/ | This computer's local Python environment |
| tools/member4/cases/ | Original baseline case packages and evidence.raw images |
| tools/member4/work/member4_setup/latest.json | Latest setup result |
| tools/member4/work/member4_setup/run-directory/report.json | A particular run's result |
| tools/member4/work/member4_setup/run-directory/tests.log | Test output |
| tools/member4/work/member4_setup/run-directory/demo.log | Baseline packaging and reproduction output |
| tools/member4/work/member4_setup/run-directory/reproduced_cases/ | Newly rebuilt case for that run |

In the table, run-directory means the actual folder name containing a UTC
timestamp and unique suffix. Each default run retains a 16 MiB reproduced image.
Skipped stages do not create their corresponding logs or outputs.

Environments, generated work, cases, and environment backups are ignored by Git.
Keep separate backups of experiment evidence you need to retain. Each teammate
should create their own environment using the setup command.

## 6 Run it again or get updates

To rerun the checks in your existing Member 4 copy, run the same command:

    .\tools\member4\setup_member4.cmd

A working environment and identical original case are reused. The script creates
a new run directory and performs a fresh image rebuild each time.

To get newer commits, first inspect the branch and your local changes:

    git branch --show-current
    git status

If you are still on member4/isolated-setup and Git reports a clean working tree:

    git pull --ff-only
    .\tools\member4\setup_member4.cmd

If there are local changes, a different branch, a conflict, or a non-fast-forward
error, keep those changes and resolve the situation with the team before updating.
A new clone into another folder is also an option. Setup itself does not commit,
push, merge, or switch Git branches.

## Optional setup modes

Run these from the repository root.

| Purpose | Command |
|---|---|
| Prepare the environment only | .\tools\member4\setup_member4.cmd --setup-only |
| Run tests without building the baseline | .\tools\member4\setup_member4.cmd --skip-demo |
| Build and verify the baseline without tests | .\tools\member4\setup_member4.cmd --skip-tests |
| List all setup options | .\tools\member4\setup_member4.cmd --help |

If Python is installed in a location the launcher cannot find, invoke it directly:

    & "C:\Path To Python\python.exe" tools/member4/bootstrap_member4.py

Replace the example path with your installed Python executable.

For setup from another operating system, use the Python entry point:

    python3 tools/member4/bootstrap_member4.py

Windows is the platform used by the dedicated Member 4 GitHub check.

## Check the result on GitHub

Open [pull request 1](https://github.com/Paveness/SynthDFBench/pull/1) and inspect
the Member 4 setup check. It runs the same automated setup in a temporary
GitHub-hosted environment and checks that the checkout stays clean.

The separate tests workflow belongs to the shared framework. At draft creation,
it had existing Member 3 provenance failures that were also present on main;
the evidence is recorded in the PR description. Inspect the individual check
and its logs instead of treating every red check as a Member 4 setup failure.

After the Member 4 workflow is merged into the default branch, a collaborator
with write access can also run it from GitHub:

1. Open the repository's Actions tab.
2. Select Member 4 setup.
3. Select Run workflow, choose the branch, and start the run.

Manual dispatch requires the workflow to be present on the default branch.
See [GitHub's manual workflow instructions](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/manually-run-a-workflow).
A GitHub workflow run does not create an environment on your own computer.

## Troubleshooting

| Problem | What to do |
|---|---|
| Repository not found or permission denied | Confirm the invited account can open the private repository and that your local Git authentication uses that account. |
| Git is not recognized | Install Git and reopen the terminal. |
| Python cannot be found | Install Python 3.10 or newer, reopen the terminal, or use the full Python path shown above. |
| The clone destination already exists | Reuse the existing Member 4 checkout or choose a new destination folder name. |
| The setup file cannot be found | Check the branch name, repository-root location, and Test-Path command in step 2. |
| A copied virtual environment does not work | Run the setup again with a working Python installation; it preserves the unusable Member 4 environment and creates a replacement. |
| A 7-Zip test is skipped | This is expected when 7-Zip is absent; the report records the skipped independent extraction check. |
| Setup reports an error | Open latest.json to identify the stage, then read tests.log or demo.log in that run's directory. Keep the failure visible rather than bypassing it to claim success. |
| A custom dataset is rejected | The optional input-dir demo expects the older standalone chrome-history clean.db and ground_truth.json format. The shared framework uses a different contract. |

## After the team merges the pull request

Once main contains tools/member4/setup_member4.cmd, new teammates can use a
fresh main-branch checkout:

    git clone --branch main https://github.com/Paveness/SynthDFBench.git SynthDFBench-member4-main
    cd .\SynthDFBench-member4-main
    .\tools\member4\setup_member4.cmd

Use this route only after the setup has been merged. An existing checkout of
the Member 4 branch still needs its own reviewed update path; merging the PR
does not switch local branches automatically.

## Further component instructions

- [Advanced setup options](../tools/member4/docs/SETUP.md)
- [Member 4 component overview](../tools/member4/README.md)
- [Shared framework integration boundary](../tools/member4/docs/INTEGRATION_BOUNDARY.md)
