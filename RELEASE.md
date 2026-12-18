# Preparing a release

This checklist governs the 1.0.1 packages; building them alone does not publish a release. Preserve the historical v0.1.0 tag and assets. The MIT license covers this package's code, not separate model weights, dependencies or operator content. Publication, tagging, stable-compatibility policy and disclosure decisions remain with the owner. No command below uploads artifacts or changes a remote.

## Version sites

A version change touches every one of these in the same commit, including the escaped form in the CLI test: `pyproject.toml`, `uv.lock` (relock with the CI-pinned uv), `README.md`, this checklist (the opening line, the wheel file name, the expected version and the platform statement), `.github/package-smoke.py` (the assertion and the PASS line), `.github/workflows/ci.yml` (the wheel file name), `tests/test_smoke.py` (the `palace N\.N\.N` pattern) and a dated `CHANGELOG.md` section. Search for both the plain and the regex-escaped spelling of the previous version before building.

## Build and inspect

Use the full development checkout with its pinned managed runtime and lockfile:

```bash
./bin/setup
```

Create a fresh artifact directory outside the checkout:

```bash
PALACE_RELEASE_DIR=$(mktemp -d "${TMPDIR:-/tmp}/palace-release.XXXXXX")
```

Build the source archive and wheel with the pinned backend:

```bash
uv build --managed-python --out-dir "$PALACE_RELEASE_DIR/dist"
```

Inspect every archive member and record artifact SHA-256 hashes. The wheel contains the `palace` package and distribution metadata/license. The source archive has an explicit allowlist of package source, metadata, lock/runtime pins, build ignore rules, README, license, changelog, this checklist selected operational documents and contribution/security/provenance notices. Neither archive should include stores, credentials, private inputs, repository planning, test caches or execution evidence. Package source and documentation can still contain pre-existing disclosures; an allowlist does not establish safe publication.

Rebuild into another fresh output directory and compare artifacts. Record actual tool/runtime versions and any nondeterminism; never infer reproducibility from one successful build. The source archive is scoped package-build input, not a complete development checkout with test wrappers, hooks and service templates.

## Clean installation

Export exact runtime requirements from the committed lockfile. Conric names its published Git release tag, which a hash-checked requirements file cannot carry, so it is excluded here and installed separately below. The lockfile retains the resolved commit as its integrity anchor:

```bash
uv export --frozen --no-dev --no-emit-project --no-emit-package conric --format requirements-txt --output-file "$PALACE_RELEASE_DIR/requirements.txt"
```

Create an outside-checkout environment:

```bash
uv venv --managed-python --python 3.12 "$PALACE_RELEASE_DIR/venv"
```

Install the hash-bound runtime dependencies, then the inspected wheel without resolving another dependency set:

```bash
uv pip install --python "$PALACE_RELEASE_DIR/venv/bin/python" --require-hashes -r "$PALACE_RELEASE_DIR/requirements.txt"
```

Install Conric from its published v1.0.1 tag without dependency resolution; verify the tag still resolves to the lockfile commit. Its only dependency, PyYAML, is already hash-installed above:

```bash
uv pip install --python "$PALACE_RELEASE_DIR/venv/bin/python" --no-deps "conric @ git+https://github.com/wolfmcnally/conric.git@v1.0.1"
```

```bash
uv pip install --python "$PALACE_RELEASE_DIR/venv/bin/python" --no-deps "$PALACE_RELEASE_DIR/dist/palace-1.0.1-py3-none-any.whl"
```

Move outside the checkout before checking import provenance:

```bash
cd "$PALACE_RELEASE_DIR"
```

```bash
./venv/bin/python -c 'import palace; print(palace.__version__, palace.__file__)'
```

Expect version `1.0.1` and a module path inside this new environment. Inspect the installed CLI and provider registry:

```bash
./venv/bin/palace --help
```

```bash
./venv/bin/palace providers list
```

Smoke-test synchronous indexing and retrieval on synthetic data with an explicitly injected deterministic embedder and reranker, or use the checkout's documented disposable HTTPS walkthrough. Do not use a production corpus or paid inference to prove packaging. Verify a matching result, recorded embedding identity, origin-preserving multi-store retrieval, and loud refusal of an incompatible identity. Do not install or restart daemons during a package smoke.

Repeat the exact-wheel installation and synthetic smoke on each claimed platform, and claim only the platforms actually run for this release. For 1.0.1 verify a local clean installation and smoke on macOS ARM64. Hosted CI on Linux x86_64 and macOS runs the same wheel smoke after push, including the opt-in vector cache parity check. Record results against the exact commit and list any additional platforms qualified independently. Releases 0.5.1 and earlier also qualified Linux ARM64. The vector cache's numbers were measured on synthetic vectors on one macOS ARM64 host. None of this establishes x86 support in general, Linux daemons, production latency or provider quality. Maintainers also run the full repository check sequence and final handoff gate against the actual delivery candidate.

## Native watcher qualification

Release qualification adds the mandatory native lane. On the qualifying macOS host, on the clean delivered release commit, run these in order:

```bash
./bin/check all
```

```bash
./bin/check native
```

```bash
./bin/check release
```

A tag requires `CHECK RELEASE VERIFIED`. A failed native run blocks the release and keeps its log and run record; `release` refuses until the most recent native run for that exact candidate on this host is a passing one, and it names every earlier failure. A later run needs operator or coordinator authority and is never automatic. A native receipt from another host never qualifies. The continuous-integration native step on the macOS runner is a detector after push: it never gates delivery and is not a release receipt. The wheel does not include checkout launchd templates, capture-hook scripts or demo launchers; those integrations require a full development checkout.

## Dogfood the release

A published release is not running on the publishing host until its supervised services run it. The editable system tool and the launchd daemons are separate: the daemons run `uv run palace … serve` from this checkout, and a running process keeps the code it started with until it restarts. After publication, on the published commit:

1. Reinstall the editable tool against the lock, as `AGENTS.md` describes, and confirm that `palace --version` reports the release.
2. Confirm with read-only commands that the release opens the operator's existing store without refusal: `palace index status`, `palace index embedder show` and `palace index vector-backend show` report the stamped identity. Take a non-destructive backup of the derived index first, for example with SQLite's online `.backup`.
3. Confirm that each installed LaunchAgent plist still equals its rendered tracked template under `daemons/`, then restart each supervised daemon in turn with `launchctl kickstart -k gui/$(id -u)/<label>`.
4. Verify the running release, not only liveness. Check for new process start times, exactly one instance of each daemon, the version reported by the capture daemon's `/health`, and clean startup log lines. Then confirm that a real change flowed from the watched root through reindex and index. Never write to the watched root to manufacture that evidence; wait for an ordinary change.

## Historical disclosures

For every authorized release, scan current source, all reachable Git history and the names and contents of every unpacked artifact. Consumer references are forbidden in current work and shipped packages. An immutable activity entry still present in the checkout counts as history only for the exact occurrence covered by a recorded decision.

Record the owner's decision once in the project context of `AGENTS.md` without quoting the sensitive text. Key the record to the original public revision, repository path, full blob ID and line. Reuse a decision to retain an already-public finding without asking again only when all three checks pass.

1. Compare the candidate with the original published entry. Verify every field of the record, an unbroken history of unchanged content and no new copy.
2. Confirm the entry and finding are absent from every release artifact, including both the wheel and source archive, even under another name.
3. Confirm the audience, distribution and access are unchanged. Keep the matched decision, scan results, candidate commit and artifact hashes with the release evidence.

Stop publication for any new, changed, moved, copied, packaged or uncertain finding until the owner resolves it. The decision covers only retention of the recorded occurrence in existing public Git history. It grants no authority to edit history, tag, publish, change access or expand distribution. All release checks and separate authorizations still apply.

## Owner publication checklist

- Confirm the version and supported scope against the [backward compatibility policy](policies/backward-compatibility.md).
- Apply the [historical disclosure rule](#historical-disclosures) to the current source, reachable history and built artifacts. Every unresolved disclosure blocks publication.
- Inspect the exact artifacts, license, dependency/model licenses, metadata and clean-install evidence; accept their hashes as the publication inputs.
- Judge the outstanding multi-store and private-provider walkthroughs separately from automated correctness.
- Select any tag, distribution channel or repository visibility change explicitly. Keep the approved commit, artifact hashes, platform/tool versions, gate receipts and disclosure disposition with the release record.

Preparation is not publication. A bounded scan can identify disclosures but cannot prove the absence of all secrets or sensitive history. Other copies and unreachable history remain outside its claim.
