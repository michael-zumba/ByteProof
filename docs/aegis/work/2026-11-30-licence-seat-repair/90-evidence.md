# Licence seat repair — Evidence

## 1. Regression tests

The new tests cover:

- replacing one registered seat while both seats are occupied;
- proving the same old seat cannot be moved twice to unlock a third machine;
- an unknown previous fingerprint cannot bypass the limit;
- automatic repair when the original network fingerprint can no longer be
  recomputed;
- repeat launches do not issue another seat move;
- a copied `license.json` without the matching OS credential copy does not
  silently move the seat;
- a customer who types the matching purchase key can still repair when the
  credential store is unavailable;
- a successful startup repair refreshes the running app immediately.

## 2. Full verification

```
$ BYTEPROOF_CI_PROGRESS=1 ./scripts/run_tests.sh
=== test_hardening.py    224 passed
=== test_license_cycle.py  5 passed
=== test_live_preview.py 164 passed
=== test_smoke.py        114 passed
All test files passed.

$ ./scripts/run_server_tests.sh -q
32 passed

$ ./venv/bin/ruff check src tests
All checks passed!

$ ./venv/bin/python scripts/check_version.py
version markers agree: 2.4.2-beta.2 (tuple (2, 4, 2, 2))
```

## 3. Real HTTP end-to-end run

The actual FastAPI service was started on localhost with the production
signing key and a temporary SQLite database. The desktop activation client
registered an old fingerprint, filled the second seat, changed to the stable
hardware identity, and ran automatic repair:

```
{"real_http_activation": true,
 "automatic_recovery": true,
 "seat_count": 2,
 "old_seat_removed": true,
 "stable_seat_present": true}
```

## 4. Installed beta

```
$ ./scripts/install_local_beta.sh dist/ByteProof.app
Installed ByteProof 2.4.2-beta.2 (signature verified).
ByteProof is running.

$ /usr/libexec/PlistBuddy -c 'Print :CFBundleShortVersionString' \
    /Applications/ByteProof.app/Contents/Info.plist
2.4.2-beta.2

$ codesign --verify --deep --strict /Applications/ByteProof.app
signature verified
```

The app bundle itself built and signed. The DMG notarisation step stopped
because Apple reports that the required developer agreement is missing or
expired; the installed `.app` is unaffected.

## 5. Production state

- The customer's two stale activations were removed before this beta work and
  replaced by a manual database backup.
- The updated licence service is not yet deployed to production.
- `api.bytemind.co.nz` therefore still uses the old service until the owner
  approves deployment.

## 6. Apple notarisation diagnosis

The supplied Developer ID certificate verifies successfully:

```
subject=UID=9AMNWJRC93, CN=Developer ID Application: YUQIAN ZHANG (9AMNWJRC93)
notBefore=Aug 15 21:14:48 2026 GMT
notAfter=Aug 16 21:14:47 2031 GMT
security verify-cert: certificate verification successful
```

The ByteMind mailbox contains:

- Apple Developer Program welcome, 16 August 2026.
- Agreement signed, 2 October 2026.
- Updated Program License Agreement notice, 14 October 2026: acceptance
  required by 13 November 2026.

Before the revised agreement was accepted, the notary history query returned:

```
HTTP status code: 403. A required agreement is missing or has expired.
```

The paid ByteMind Apple account showed:

- Membership active, renewing 16 August 2027.
- Revised Developer Program License Agreement issued 30 October 2026.
- Revised agreement accepted 30 November 2026.
- App Store Connect agreement banner cleared after refresh.

Acceptance alone did not immediately fix the CLI. The saved
`ByteProof-Notary` profile still returned 403, while the same active API key
(issuer `4a210256-ba54-4fac-a044-fff16d68b276`) returned the submission
history when invoked directly. Re-storing that existing key in the local
profile fixed the mismatch.

## 7. Packaging fixes

- `BYTEPROOF_SKIP_NOTARIZE=1` now skips both app and DMG notarisation.
- The local beta was rebuilt successfully; the Developer ID-signed app and DMG
  completed without an Apple notary request.
- `scripts/notarize.sh` now preflights the notary account and emits the exact
  agreement remediation when Apple returns the 403.
- The stale `ByteProof-Notary` keychain profile was refreshed from the active
  team key after Apple accepted the revised agreement.
- A duplicate completion message was removed.

## 8. Continuity audit

Before `docs/aegis/continuity.json`, the deterministic audit returned `fail`
with no structured state. After adding the snapshot, it returns `warn`:

```
[PASS] authoritative-objective
[PASS] structured-state
[PASS] objective-drift
[WARN] state-integrity
[WARN] correction-path
[WARN] continuity-verifier
[WARN] actual-restart-proof
[WARN] authority-exceptions
[WARN] commercial-outcome
[WARN] scheduler-health
```

The warnings match the project: ByteProof is not an autonomous scheduled
agent, restart durability is repository-based, and the remaining actions
require human authority.

## 9. Final verification and report

```
Desktop suite:          509 passed
Licence-service suite:   32 passed
Ruff:                   All checks passed
Shell syntax:           All four scripts passed
Dependency checks:      No broken requirements
Signing-key fingerprint: fa2f8694b2b77138 (server == app)
Installed app:          2.4.2-beta.2, signature verified
Vulnerability scan:     no known vulnerabilities (certifi 2026.10.18)
App notarisation:       Accepted 4c656a3c-0042-49de-a1af-decb392c6ef7
DMG notarisation:       Accepted 07ba222b-c388-44ae-8e08-266c0022d26c
Stapler:                app and DMG tickets validated
Gatekeeper:             both artifacts accepted as Notarized Developer ID
DMG SHA-256:            3b2e73ef2edb1db8e29cc3835cf066d745f1def2ce1112e116c1752bd92e31c6
```

`certifi` 2026.7.22 was pinned by the desktop requirements but is affected by
`PYSEC-2026-4320`; the fixed 2026.10.18 release is now installed and packaged.
The server runtime and test dependencies were also pinned to the exact
versions that passed the service suite.

The rendered audit report is saved at
`docs/reports/ByteProof_Licence_and_Apple_Release_Audit_2026-11-30.docx`.
It was rendered to three pages and inspected page by page with no clipping,
overlap, missing glyphs, or broken tables.

