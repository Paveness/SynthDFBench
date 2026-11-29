# Preserve the shared framework during Member 4 development

The repository already implements shared plugin contracts, manifests, case IDs,
storage, validation, and evaluation. The earlier Member 4 component uses a
different standalone case format, so it is retained under tools/member4 for
independent development and verification.

This addition does not register a new core plugin or change any existing
framework file. Installing the main project still discovers packages under src,
while this component runs from its own directory using the standard library.
Its cases are not presented as interchangeable with shared-framework cases.

When integrating the real image builder, follow docs/architecture.md and the
ImageBuilder interface in src/synthdfbench/plugins/base.py. The core must remain
the single owner of shared case IDs, manifests, seeds, and publication. The
builder receives the mutated ArtifactSet and writes only its image outputs.
The FAT16 writer can be adapted through that interface in a separate reviewed
change. Do not replace the shared storage or manifest modules with the
standalone versions in this directory.

The current development command creates its virtual environment, fixtures,
cases, reports, and reproduction outputs inside tools/member4. It does not
install or upgrade the shared project's packages and does not run Git commands.

The new GitHub Actions job has read-only repository permissions and checks
that setup leaves the checkout clean. It uses pull_request rather than the
privileged pull_request_target event. The existing test workflow is retained
as it was; it continues to validate the main framework separately.

Review the proposed additions in their own branch and pull request. Merging
that pull request is a team decision. Existing branch history is not rewritten.
