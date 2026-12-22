## What changed

Describe the user-visible change.

## Verification

- [ ] Tests/checks run and results recorded.
- [ ] Documentation and `DEVELOPMENT_ROADMAP.md` match the implementation.

## Merge check for this private repository

GitHub Free does not enforce required checks for a private repository. Before merging, manually confirm every CI job is green; use a feature branch and PR, and do not push directly to `main`. This is a voluntary process, not a server-enforced rule.

- [ ] Every CI job has completed successfully.
- [ ] Changes were reviewed before merge.

## Data and security

- [ ] No real credentials, personal data, or production traces were added.
- [ ] Trace privacy, filesystem access, network access, and subprocess behavior were considered.
- [ ] Generated or untrusted code is not executed without the documented boundary.

## Compatibility

- [ ] Public API and trace schema changes are described.
- [ ] New dependencies are optional where practical and have a reviewed version/license.
