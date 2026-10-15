# Using the SynthDFBench GitHub repository

The private repository is https://github.com/Paveness/SynthDFBench.

Git records versions of your project on your computer. GitHub stores the versions
you push online so you can restore them and collaborate with your teammates.

## What is stored

The repository contains Python source, tests, JSON schemas, example configurations,
documentation, dependency constraints and the GitHub Actions test workflow.

Generated `cases/`, `experiments/` and `results/` folders are excluded, as are virtual
environments, Python caches and local secret settings. These files stay on your
computer; a GitHub push is not a backup of them. Keep separate backups of experiment
evidence and results you need for the project report. Share selected synthetic
results deliberately when the team agrees how to store them.

## Save a completed change

From the project folder, inspect the changes:

```cmd
git status
git diff
```

Purpose: see which files changed before including them in the next saved version.

For code changes, run the relevant tests (the full suite is shown here):

```cmd
python -m unittest discover -s tests -v
```

Purpose: check that your change still works with the rest of the framework.

Select the intended files, inspect what you selected, then save a commit:

```cmd
git add src tests docs
git diff --cached --stat
git diff --cached
git commit -m "Describe the change you completed"
git push
```

Adjust the `git add` paths to the files you actually changed, such as `README.md`,
`examples` or `schemas`. `git add` selects content for a commit. `git commit` saves
the selected version locally. `git push` sends your commits to GitHub. Editing a
file alone does not update the GitHub repository.

## Work with teammates

The owner can invite a teammate through the repository's Settings > Collaborators.
Invite the intended GitHub username. The teammate must accept the invitation before
cloning the private repository. No teammates are invited automatically by setup.

For a new feature, start from a clean working directory and an updated main branch:

```cmd
git switch main
git pull --ff-only
git switch -c feature/describe-your-feature
```

Purpose: give your work its own branch while keeping the shared main branch clear.
Replace `describe-your-feature` with a short name for the actual work.

After committing on that branch:

```cmd
git push -u origin feature/describe-your-feature
```

Open a pull request on GitHub so a teammate can review the change and its checks
before merging it into main. Agree on plugin contracts early and make small changes
that can be integrated and tested together.

If a pull cannot fast-forward or Git reports conflicts, inspect the situation before
continuing. Do not use a force push or discard commands as a routine fix.

## Automatic checks

The existing GitHub Actions workflow runs the unit tests and a generation/validation
smoke test on Windows and Ubuntu with Python 3.11, 3.12 and 3.13 for pushes and pull
requests. Check the repository's Actions tab for the actual outcome of each run.
Local passing tests do not by themselves establish that the remote jobs passed.

## First clone

```cmd
git clone https://github.com/Paveness/SynthDFBench.git
cd SynthDFBench
py -m venv .venv
.venv\Scripts\activate
python -m pip install -c constraints.txt -e .
python -m unittest discover -s tests -v
```

The virtual environment keeps project dependencies separate from other Python
projects. Follow README.md to generate your own cases and record tool attempts;
the owner's local experiment/results folders are not included in the clone.
