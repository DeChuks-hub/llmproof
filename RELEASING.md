# Releasing llmproof

Every step here is done by the maintainer, by hand. Nothing in it runs on its own: no tool, script or agent
working on llmproof pushes a `v*` tag, because a pushed `v*` tag starts `release.yml`, which publishes to PyPI.

## Once, before the first release

1. Make the repository public.
2. Switch on private vulnerability reporting in the repository's security settings. SECURITY.md sends every
   report there.
3. On PyPI, add a pending trusted publisher for the project `llmproof`:
   - owner: `DeChuks-hub`
   - repository: `llmproof`
   - workflow: `release.yml`
   - environment: `pypi`
4. In the repository's settings, make yourself a required reviewer of the `pypi` environment. Nothing then
   reaches PyPI without your approval.

## A release candidate first

The release candidate is the end-to-end rehearsal: tests, security scans, the build, the attestations,
trusted publishing and your approval, all as the real release will run them. It is also the
trusted-publishing dry run HARDENING.md (T13) waits for: a private repository can't make GitHub's artifact
attestations, so it can't be rehearsed sooner.

1. Set the version, the same in every place the version test checks:
   - `0.1.0rc1` in `pyproject.toml` and `src/llmproof/__init__.py`;
   - `0.1.0-rc.1` (npm's spelling) in `vscode/package.json` and `plugin/.claude-plugin/plugin.json`;
   - the CHANGELOG's heading: `## 0.1.0rc1 (date)`.
2. Commit and push. Then start CI by hand on that commit (Actions, ci, Run workflow, on `main`), so it runs
   on Windows and macOS as well as Linux, and wait for every job to pass. A push alone tests on Linux only.
3. Tag the commit and push the tag:

   ```text
   git tag v0.1.0rc1
   git push origin v0.1.0rc1
   ```

   `release.yml` runs the tests and the security scans, builds the files, attests them, and waits for your
   approval on the `pypi` environment.
4. Approve the deployment. Then, in a new virtual environment:

   ```text
   pip install --pre llmproof==0.1.0rc1
   llmproof demo
   gh attestation verify <the downloaded wheel> --repo DeChuks-hub/llmproof
   ```

   The demo must end PROVEN with exit code 1, and the attestation must verify.

## The release

The same steps, with the version `0.1.0` everywhere (npm's spelling is the same) and the tag `v0.1.0`. Then
tick T13 in HARDENING.md with the release run's link.
