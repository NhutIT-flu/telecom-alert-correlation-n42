# PR #70 — response to Technical Lead review

## Implemented controls

1. Activation defaults closed. Registry permits BGP publication only when the
   deployment explicitly configures N42_BGP_LAB_DEVICE_IDS. The normalizer and
   worker both receive the same UUID allowlist via the lab Compose overlay.
   Only lab-adjchange-v1 Down/Established is accepted for these devices.
   Unknown devices/profiles and all XRv profiles are denied. The old
   N42_BGP_XRV_UP_CONFIRMED switch no longer authorizes or interprets XRv Up.
2. Unsupported/unverified BGP remains a typed partial BGP input with known
   peer/VRF retained, no inferred session state. Input classification returns
   INVALID_FOR_RULE, which commits the existing BLOCKED_FOR_QUIET guard.
   Guard scope is session when identity is complete, otherwise device/scope.
   Processed status, worker restart and another DOWN do not release it.
3. Timer checks current device authorization and accepted provenance of the
   exact start locator. Legacy/unproven checkpoints cannot activate merely
   because another accepted event exists for the same peer.
4. Guard handling reuses the existing transactional storage/receipt mechanism.
   No table, timer service, automatic raw discard or global coverage override.
   Guards are specific to BGP and do not block Link Flap. Guard clearance still
   requires the existing controlled rebuild/retry process with corrected input;
   this change adds no unaudited automatic reset or new administrative endpoint.

## Validation

- Final PostgreSQL Docker regression: 137 passed, 0 skipped. Includes boundary
  29/30/31, persistent guards after processed/restart/repeated DOWN, config
  revocation, exact anchor provenance and the existing lifecycle regressions.
- Additional PostgreSQL completeness/eviction/cache/guard regressions:
  26 passed, with explicit synthetic BGP device approval in their test fixture.
- Full Windows pytest before final anchor hardening: 948 passed, 301 skipped;
  3186 subtests passed. Final modified BGP paths rechecked by the PostgreSQL
  suite and focused unit tests. CI reruns the complete Linux/DB suite after push.
- Black/Flake8 passed; XML test outputs retained locally.
- Canary evidence and effective timestamps are recorded separately in
  bgp-review-canary-evidence.json, including independent Link Flap behavior.
  Final VRF: bgp-review-1797955857. Peer .68 DOWN 16:10:57 UTC,
  activation effective 16:11:27, recovery 16:12:02. Peers .69/.70 produced
  no alerts; their partial inputs were processed with unresolved session guards
  surviving a worker restart. A subsequent DOWN for .69 remains
  pending/BLOCKED_REBUILD under the existing barrier (expected, not discarded).
  Independent Ethernet1/5857 Link Flap activated and recovered with six evidence
  events. API returned HTTP 200 and worker/coverage remained running.

## Remaining human acceptance

Actual XRv Up semantics, BE1/BE2 input-contract acknowledgement and QA N42-42
acceptance remain outstanding. This implementation closes XRv execution until
that work is accepted; simulator results do not constitute actual XRv acceptance.
No Jira state/owner or review approval is changed on behalf of team members.

## Operations

Set N42_BGP_LAB_DEVICE_IDS to approved simulator UUIDs for both processes when
using compose.bgp-lab.yml. Empty/missing configuration keeps activation closed.
Remove a UUID to block its events and existing timers; reload/recreate both
processes together. Published revisions must retain their activation timestamp.
To turn BGP off, disable its rule revision without deleting history/evidence.
Clock verification expiration still blocks coverage normally.
