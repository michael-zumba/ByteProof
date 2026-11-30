# Licence seat repair — Checkpoint

## Why 2.4.1 was not enough

The 2.4.1 stable hardware fingerprint prevents new activations from moving
with the network. Its upgrade repair, however, only recognised a stored
licence when the *current* legacy network fingerprint still matched.

That misses the exact affected case:

1. The old build registered fingerprint A.
2. The network or hostname changed, so the current legacy value is B.
3. The customer reactivated under the old build and occupied the second seat.
4. The new app can no longer recompute A, so it treats the stored licence as a
   different computer. At the two-seat limit, ordinary activation cannot
   repair it either.

## What changed

- The activation API accepts an optional
  `previous_machine_fingerprint`.
- The SQLite store replaces that registered row with the current fingerprint
  inside the existing `BEGIN IMMEDIATE` transaction. Device count is
  unchanged; no temporary free seat exists for a race to consume.
- An unknown previous fingerprint falls back to normal activation and cannot
  bypass the limit.
- Startup recognises a cryptographically valid but device-stale service
  licence. The signed machine identity and the editable JSON must agree, and a
  matching local OS credential-store copy is required for automatic repair.
- A copied `license.json` without that credential-store evidence does not
  move the original customer's seat.
- If the credential store is unavailable, typing the matching purchase key
  authorises the same atomic seat move.
- A successful repair updates the running window immediately instead of
  leaving it in trial/free mode until the next launch.

## Compatibility

- Old clients continue to call activation without the optional field.
- The new client remains safe against an old service: repair reports its
  error and leaves the local licence intact; the service update enables the
  automatic repair.
- Existing release revocation, portal release, and two-device rules are
  unchanged.

## Remaining integration step

The desktop beta is installed locally. The updated licence-service code must
be deployed to `api.bytemind.co.nz` before automatic repair is active for
customers. That deployment is an integration decision for the owner.

## Apple notarisation audit

The notarisation failure is not an expired membership or certificate. The
paid Apple Developer Program welcome arrived on 16 August 2026, the existing
Program License Agreement was signed on 2 October, and the supplied Developer
ID certificate verifies through 16 August 2031.

Apple sent a revised Program License Agreement, issued on 30 October 2026.
The Team Agent accepted it on 30 November. Apple's developer page and App
Store Connect agreement banner then cleared.

A second failure remained after acceptance: the saved `ByteProof-Notary`
profile returned 403 even though its active Developer API key worked when
tested directly. The same already-authorized key was re-stored in the local
profile. The profile then returned the notary history successfully.

The app submission `4c656a3c-0042-49de-a1af-decb392c6ef7` and DMG submission
`07ba222b-c388-44ae-8e08-266c0022d26c` were both accepted. Their tickets were
stapled, and Gatekeeper accepted both artifacts as Notarized Developer ID.

The packaging wrapper also had a concrete defect: the local-beta
`BYTEPROOF_SKIP_NOTARIZE=1` flag skipped app notarisation but still submitted
the DMG. The flag now skips both requests, while retaining Developer ID
signing. The production notarisation wrapper now performs an agreement
preflight and prints the account action instead of only the generic 403.

The dependency audit found `PYSEC-2026-4320` in the pinned `certifi`
2026.7.22 release. The app now ships 2026.10.18, and the licence-service
runtime and test requirements are pinned to the exact versions exercised by
the passing suite.

## Continuity audit

The initial deterministic audit failed because durable state was prose-only.
`docs/aegis/continuity.json` now records the mandate hash, explicit
human-required approvals, and limits on restart, scheduler, and commercial
claims. The rerun is `warn`, with only intentional limitations and human-gated
operations remaining.

