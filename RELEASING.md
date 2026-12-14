# Releasing llmproof

Every step here is done by the maintainer, by hand. Nothing in it runs on its own: no tool, script or agent
working on llmproof pushes a `v*` tag, because a pushed `v*` tag starts `release.yml`, which publishes to PyPI.

## Once, before the first release

1. Make the repository public. Before you do, scan the whole history once more for secrets and personal data
   (HARDENING.md, G8 and L7): everything in it becomes public.
2. Switch on private vulnerability reporting: the repository's **Settings**, then **Security** (Advanced
   Security on some accounts), then **Private vulnerability reporting**, **Enable**. SECURITY.md sends every
   report there.
3. Make the `pypi` environment that the publish job waits in: **Settings**, **Environments**, **New
   environment**, name it `pypi` exactly, **Configure environment**. Then:
   - under **Deployment protection rules**, tick **Required reviewers** and add yourself, then **Save protection
     rules**. Nothing reaches PyPI until you approve the run;
   - under **Deployment branches and tags**, choose **Selected branches and tags** and add the tag rule `v*`, so
     only a version tag can deploy there.
4. On PyPI, add the pending trusted publisher. It is the only way llmproof's workflow can publish: no token is
   stored anywhere.
   - Check that the name is still free: https://pypi.org/project/llmproof/ must say "Not Found". A pending
     publisher doesn't reserve it, and if someone takes the name first, PyPI drops yours.
   - Sign in to pypi.org (two-factor authentication on), open your account menu, and choose **Publishing**.
   - Under adding a new pending publisher, choose **GitHub**, and fill in: PyPI project name `llmproof`, owner
     `DeChuks-hub`, repository name `llmproof`, workflow name `release.yml`, environment name `pypi`. Each must
     be exactly that: PyPI checks them against the token GitHub gives the publish job.
   - Choose **Add**. The publisher shows as pending until the first upload, which makes it the project's own.
   Do this shortly before the release candidate below, so the name can't be taken in between.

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

   If the run fails before PyPI, nothing was published, but the tag stays: a pushed tag is never moved. Fix
   the cause, then give the next candidate its own number (`0.1.0rc2`, `-rc.2` in npm's spelling) and its own
   tag. That is what happened on 14 December 2026: v0.1.0rc1's run stopped at two jobs no run before it had
   tried, v0.1.0rc2's at the attestation of the bill of materials, and 0.1.0rc3 reached PyPI.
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

In the release commit, before the tag, point the README's install back at PyPI: `pip install llmproof pytest`
and `uvx --with pytest llmproof demo` in "Try it in a minute", without the sentence that says llmproof isn't on
PyPI yet. PyPI shows the README as the project's page. Until the release candidate's upload makes the name
yours, the README installs from GitHub, so no one following it gets a package someone else uploaded as llmproof.
