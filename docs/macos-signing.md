# Signing PiNT Flow for Apple Silicon

The regular macOS workflow makes an ad hoc test image. Only the manual
**Protected Flow macOS signing** workflow produces a release candidate.
It follows PiNT Desktop commit 561ac3742f5e364a663b11c12cd4fc9a1a000cd6.
It cannot publish a release.

## Before the first dispatch

Protect main and review all workflows that could access the environment.
Create **flow-macos-signing** in ReeceRRG12/PiNT-Flow. Allow only the
selected branch main and no tags. Require ReeceRRG12 to review deployments,
allow self-review for solo dispatch and disable administrator bypass.
Check these rules before adding any credentials. A workflow name alone
does not enforce them. Keep these six secrets in this environment only.

- `MACOS_CERTIFICATE_P12_BASE64` and `MACOS_CERTIFICATE_PASSWORD`
- `APPLE_TEAM_ID`, `APPLE_ID` and `APPLE_APP_SPECIFIC_PASSWORD`
- `PILOT_ARCHIVE_PASSWORD` (a separate random passphrase of at least 24 characters)

## Running the pilot

After the regular hosted checks pass and the reviewed commit is approved
for main, ReeceRRG12 selects main in **Run workflow** and enters its full
commit ID as `release_sha`. Check the workflow, actor, commit and build
before approving the deployment. Reject reruns and unexpected requests.
Use a fresh dispatch for any retry.

The build tests the desktop and bundled helper without signing credentials.
The signing job inspects the candidate on a fresh hosted Mac. It uses
hardened runtime without exceptions. Check any failure before considering
entitlement changes. The app goes to Apple in a temporary ZIP. Both the
app and disk image must pass notarisation, stapling and Gatekeeper checks.
The job compares the mounted app with the signed original and checks
passive startup after credential cleanup.

Logs, artifact metadata and the unsigned build are public. Only the signed
payload is encrypted. Download the encrypted artifact within one day and
compare the SHA-256 of `private-pilot.dmg` with the signing log. On a trusted
review machine, open the encrypted image using the system password prompt.
Check the commit in `receipt.json` and run `shasum -a 256 -c SHA256SUMS.txt`
inside the image. Verify the inner DMG and its app before staging.
Do not launch Flow on a machine under a networking hold.

## Release handover

Stage only `PiNT-Flow-<version>-macOS-arm64.dmg` from the encrypted image.
The regular macOS artifact uses the same filename. Exclude it from staging.
Use the Windows x64 installer and Linux headless archive for the same commit
and the matching Cygwin source. Regenerate the combined SHA256SUMS.txt from
these four files. Keep the pilot receipt, individual checksum file, ZIP and
encrypted container out of the release. Publication requires separate approval.
