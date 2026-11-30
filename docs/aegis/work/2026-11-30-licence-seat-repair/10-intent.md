# Licence seat repair — Intent

## Owner request

"Make sure the 2.4.1 and onwards will not have this licence issue. Do a
thorough technical check for me to fix this potential ongoing problem."

The support incident was a customer on one laptop reaching the two-computer
limit. The service showed two stale activations for the same hostname, 18
minutes apart, created before 2.4.1.

## Goal

- A genuine licence whose machine identity changed must repair itself without
  consuming a spare seat or requiring support to delete both activations.
- The repair must work even when both seats are already occupied.
- The device limit must remain exactly two; a repair moves one row and never
  raises the count.
- A copied licence file must not silently take over a seat. Automatic repair
  requires the matching OS credential-store copy; a customer can still
  authorise recovery by typing the purchase key.
- The fixed build must ship as the next beta first and be installed locally
  for the owner.

## Non-goals

- Adding devices or changing the two-computer product limit.
- Loosening signed-key, revocation, portal, or Stripe checks.
- Publishing an official release. That still requires the owner's explicit
  release instruction.

