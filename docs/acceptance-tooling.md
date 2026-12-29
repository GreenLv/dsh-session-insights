# Acceptance tooling and CI coverage

The source CI runs the Python suite for each declared OS/Python combination.
Every cell installs and names the single current rc.2 runtime
(`tests/dsh-runtime`, exact `0.4.0-rc.2`); there is no separate compatibility
runtime and no compatibility lane. The Node suite runs in each DSH contract
cell. The contract cells cover the Node 24.22.3 floor on Linux, macOS and
Windows plus one Linux Node 26.13.1 probe of the same rc.2 host.
Target-sensitive tests check the resolved package identity; a matrix label
alone is not evidence of the runtime actually used.

The dependency audit binds root production/full, the exact rc.2 runtime/host trees, and Python separately. Root and runtime findings fail. A host finding requires an explicit maintainer decision bound to the current product/host version, manifest/lock hashes and reviewed report. Earlier decisions are historical. If the exact findings are accepted, the raw host scan retains exit 1 and the result is `accepted_known_risk`. Scanner errors, missing captures, changed inputs and unreviewed findings fail.

The session check writes an `environment/change` event with the official JSONL provider and reads it through a new session query. The analyzer tests cover directory selection and privacy separately.

The registry contract runs the seven plugin tools on the native registry and through the programmatic tool calling (PTC) SDK. The native step captures its declarations when created. PTC binds its SDK when the prompt is assembled. The checks use synthetic responses and no model. They verify that cancellation stops new tool dispatches and that the Agent releases its retained process. Unmounting a registry alone does not cancel arbitrary timers in a retained Node process. Profile checks that invoke definitions directly verify plugin behavior separately.

The sole producer writes a `dsh-session-insights/canonical-artifact/2` receipt and prints both the tarball and receipt SHA-256. Receivers obtain the exact full source commit and both digests independently from the trusted producer readback, never from the receipt they are checking. The shared verifier rejects missing producer/input identity, changed pack inputs, wrong commit, digests or package inventory. It records producer tools rather than substituting the receiving machine's tools.

Run profile acceptance as `node scripts/verify_profile_acceptance.mjs <artifact-dir> <official-host-root> <web|headless> <expected-commit> <expected-tgz-sha256> <expected-receipt-sha256>`. Run the candidate validator as `node scripts/verify_candidate.mjs <installed-package-dir> <new-output-dir> <tarball-path> <receipt-path> <expected-commit> <expected-tgz-sha256> <expected-receipt-sha256>`. Portable host acceptance and its Windows workflow require `--receipt` and `--receipt-sha256` in addition to their existing exact commit and tarball digest. Older `/1` development receipts cannot satisfy this contract.

Profile acceptance witnesses the persisted source logs of its target and non-target fixtures before and after the real operation interval: loss, replacement, addition or read failure is never recorded as unchanged, and the operation, witness and cleanup outcomes stay separate terminal states.

The 0.8.0 Zod policy remains historical and cannot authorize anything current. Scanner errors, missing/skipped steps, cancellation, invalid JSON, input drift, capture/cleanup failures and unreviewed findings fail the job. Reassessment cannot erase a capture failure or change a receipt's tree/scope attribution. See the [security policy](../SECURITY.md#known-upstream-dependency-gap) for the applicable decisions.

The profile and portable scripts use isolated test homes. A failed operation
or failed cleanup produces a failed outcome. Profile cleanup attempts each
owned resource independently and does not turn a missing receipt into a pass.
Stage, error type and bounded system error code may be retained as local JSON
diagnostics; arbitrary exception messages, subprocess output, credentials and
local paths are not copied into those diagnostics. They are classifications,
not full traces or proof that an installation or host loaded successfully.

Each invocation uses a new isolated test tree. These tools do not resume a
prior interrupted installation or silently reuse earlier acceptance evidence.
They refuse to overwrite a prior receipt or reuse an existing result directory;
the portable tool reserves its receipt path before installation. An interrupted
reservation remains a named obstruction: inspect the retained batch and use a
fresh result path rather than blindly removing it. If a profile or its owner
cannot be confirmed stopped, the tool retains the potentially active tree.
Inspect the recorded result and cleanup status before starting a new batch.
Source checks, exact packaged-artifact tests, real host loading and platform
GUI/model acceptance remain separate evidence.

Validate a historical reader-review receipt against the checkout it names or
the commit recorded by its release, since each receipt binds the exact
document bytes. Use the current README and changelog on `main` for updated
reader guidance.

Use the release receipt and its named tarball to verify a published npm package.
A local pack from `main` reflects the checkout's current files.
