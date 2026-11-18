# Deterministic FAT16 disk images

The `fat16-image` image-builder packages the **mutated artifact bundle only** in
a real raw disk image, `evidence/evidence.dd`. It writes an MBR partition table
and one FAT16 filesystem. All source files, including declared SQLite WAL/SHM
sidecars, retain their exact bytes and original names through VFAT long filename
entries. Clean artifacts and ground truth remain outside the image.

No filesystem driver, mounting step, administrator access, external formatter or
additional Python dependency is needed to create the image. The builder writes
only a newly created file in the pipeline's evidence staging directory.

The integrated implementation was selected from the existing repository branch
`codex/complete-working-mvp`, commit
`74c7a66831e763e1a4337bcbb0de8d80d23498ac`. It uses the shared core contracts. The
standalone Member 4 case repository/manifest format remains separate.

## Generate and validate

From the repository root in Windows PowerShell:

```powershell
.venv\Scripts\python.exe -m synthdfbench generate --image-builder fat16-image --case-id CASE-FAT16-FIRST
.venv\Scripts\python.exe -m synthdfbench validate cases/CASE-FAT16-FIRST
```

Use a new case ID if it already exists. These commands use the demo SQLite
generator and unchanged control by default. To build matching control and
corrupted images, pass the builder to the existing experiment command:

```powershell
.venv\Scripts\python.exe -m synthdfbench experiment --config examples/sqlite-demo-title-bitflip.toml --image-builder fat16-image --severities 0.1 0.2 0.4 --experiment-id EXP-FAT16-FIRST
```

The image is about 33 MiB with the default options: a 32 MiB partition following
a 1 MiB alignment gap. The size is fixed for a given option set, even for a small
SQLite database. An experiment with four cases therefore needs about 132 MiB
for its images, plus its artifacts, manifests and results.

For another partition size, add this section to your TOML configuration:

```toml
[run.image_builder]
name = "fat16-image"

[run.image_builder.options]
volume_size_mib = 64
```

`volume_size_mib` accepts integer values from 16 to 256. Generation fails clearly
if the bundle does not fit. Increase this value or reduce the generated dataset;
no artifact is truncated to make it fit.

## Examine the image externally

In Autopsy, create/open a case and choose **Add Data Source → Disk Image or VM
File**. Select the generated `evidence.dd`, use 512-byte sectors (Auto Detect is
normally sufficient) and UTC for the synthetic FAT file timestamps. Browse the
FAT16 root directory to find the SQLite database. The image contains the same
mutated file as `artifacts/mutated/`; a clean image has unchanged artifact bytes.
Autopsy documents raw `.dd` support and these data-source choices in its
[data-source guide](https://www.sleuthkit.org/autopsy/docs/user-docs/4.22.0/ds_page.html).

With a separately installed Sleuth Kit, inspect the filesystem without mounting:

```powershell
mmls cases/CASE-FAT16-FIRST/evidence/evidence.dd
fsstat -o 2048 cases/CASE-FAT16-FIRST/evidence/evidence.dd
fls -o 2048 cases/CASE-FAT16-FIRST/evidence/evidence.dd
```

The partition starts at sector **2048** and each sector has **512 bytes**.
The `-o` option uses a sector offset, as documented by
[fsstat](https://www.sleuthkit.org/sleuthkit/man/fsstat.html) and
[fls](https://www.sleuthkit.org/sleuthkit/man/fls.html).

Finding files in a valid filesystem verifies packaging. It does not establish
that a forensic tool recovered the correct SQLite rows. Export the actual
results, record the tool/version/settings and score the export against the
independent ground truth using the existing tool-run and reporting workflow.

## Reproducibility and limits

- Partition geometry, serial number, volume label, directory ordering, FAT
  allocation and timestamps are fixed. FAT dates are synthetic **2025-01-01
  00:00:00** and carry no investigative timestamp meaning.
- Identical input filenames/bytes and builder options produce identical image
  bytes, independently of case ID, stage seed, input list order or host clock.
  The surrounding manifest still records the actual generation time.
- The supported bundle is a flat set of files at the filesystem root. Nested
  paths fail explicitly. Filenames must be unique ignoring case and contain
  1–255 BMP Unicode characters, excluding surrogates and U+FFFE/U+FFFF;
  supplementary characters such as emoji are rejected. The fixed root directory has 512 entries, including the volume
  label, short aliases and long-name entries; long names reduce file capacity.
- This image models allocated-file packaging. It does not simulate a complete
  user's operating system, NTFS, deleted filesystem entries, a disk acquisition,
  E01 compression, disk-level damage or historical file slack.
- SQLite mutations happen before packaging. A valid FAT filesystem can contain
  a deliberately damaged SQLite database. Unallocated sectors and cluster slack
  are zero-filled; no clean artifact bytes are hidden in those areas.

The layout follows Microsoft's FAT16/VFAT structures; FAT type is determined
from the data-cluster count rather than the human-readable filesystem label.
See the [Microsoft FAT specification](https://www.scs.stanford.edu/~zyedidia/docs/_other/fat.pdf).

## Independent Sleuth Kit verification

```powershell
.venv\Scripts\python.exe -m pytest tests/test_fat16_image.py -q
```

The tests independently parse the MBR, BIOS parameter block, both FAT copies,
VFAT checksums/filenames and cluster chains. They recover exact file contents,
exercise several partition sizes, check byte-for-byte reproducibility and verify
capacity/name errors. These are software checks; an independent filesystem
reader must also verify the generated candidate image.

The source branch recorded earlier pyfatfs/Sleuth Kit checks, including a WAL
fixture. Keep fresh tool logs, versions, hashes and extracted-byte comparisons
for the image you use. For the current paired database/WAL workflow, including
complete-transaction truncation and scoring, see the [WAL walkthrough](sqlite-wal.md).

To repeat this check with your own installed Sleuth Kit and a new output folder:

```powershell
.venv\Scripts\python.exe scripts/verify_tsk_image.py cases/CASE-FAT16-FIRST --tool-dir path/to/sleuthkit/bin --output-dir results/verification/my-fat16-check
```

The script validates the case before and after external reads, runs `mmls`,
`fsstat`, `fls` and `icat`, checks the filesystem's filenames and extracts every
artifact for SHA-256 comparison. It fails on any mismatch. An output folder must
be new and outside the source case so previous evidence cannot be replaced.

Autopsy/SQLite recovery benchmark outcomes must be recorded after running those
tools on the actual generated cases; filesystem packaging verification does not
establish row recovery.

## Reproduce a saved case

Replay a saved effective recipe with a fresh case ID and output root:

~~~cmd
.venv\Scripts\python.exe -m synthdfbench reproduce cases/CASE-FAT16-FIRST --output-dir cases --case-id CASE-FAT16-REPLAY
~~~

The command validates the source, checks plugin identities and compares actual
clean/mutated/image hashes plus semantic truth before publishing the new case.
Different runtimes or dependency versions can change generated bytes; a mismatch
fails rather than replacing the source or claiming success. IDs, timestamps and
logs differ intentionally. Existing destination IDs cannot be overwritten.
