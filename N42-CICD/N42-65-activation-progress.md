# N42-65 — activation implementation status

Latest review remediation supersedes the activation policy below: see
PR70-review-response.md and bgp-review-canary-evidence.json. Activation now
defaults closed and accepts only explicit simulator device UUIDs for
lab-adjchange-v1. Both XRv directions remain blocked; the old XRv Up environment
switch has been retired. Earlier results below are historical.

## Current result — 2026-12-22, final successful canary

**BGP revision 1 enabled in the Docker simulator lab.**

WSL clock investigation found Ubuntu systemd-timesyncd active with a measured
-3.236929 second offset while Docker shares its kernel clock. Stopped Ubuntu
NTP with `wsl -d Ubuntu -u root -- timedatectl set-ntp false`, selected
`hyperv_clocksource_tsc_page` instead of `tsc` in Docker WSL, and synchronized
RTC with `hwclock -s`. The first transitional monitor still saw one backward
step; a new 50-second monitor afterward recorded zero backward steps. Coverage
remained running throughout the successful canary. Windows time service was
not NTP synchronized; the lab currently follows host/RTC time. This is a lab
clock repair, not evidence of externally certified wall-clock accuracy.

Peer 192.0.2.67, VRF bgp-canary, simulator cisco001:

- DOWN source time: 2026-12-22 14:48:30 UTC.
- Alert activation effective time: 14:49:00 UTC, exactly 30 seconds later.
- Alert confirmed active in DB and HTTP API before recovery.
- ESTABLISHED source time: 14:49:35 UTC (65 seconds after DOWN).
- Final alert recovered, event_count=2; both event locators processed/linked.
- API HTTP 200 reports recovered; worker healthy/running and coverage running.
- Alert ID: b5d81a16-cd8e-4c4b-8aff-846838c11ad9.

Evidence: `bgp-canary-2026-12-22.json` contains committed event locators,
alert/evidence/history, coverage and HTTP output with assertions.
Final Docker PostgreSQL regression including registry/bootstrap: **101 passed**,
no skipped tests, two dependency deprecation warnings. Black/Flake8 and
git diff --check passed for changed source files.

This acceptance uses the explicit synthetic lab profile Down/Established; it
does not validate actual XRv Up semantics. N42_BGP_XRV_UP_CONFIRMED remains false.
Device clock verification expires at the previously recorded four-hour bound;
coverage will block if it expires, so reverify before further lab use.

## Durable local deployment

Built `n42-bgp-lab:local` from the existing local lab image using
`N42-CICD/Dockerfile.bgp-lab`, then recreated app and worker through Compose with
`N42-CICD/compose.bgp-lab.yml` as the final overlay. PostgreSQL data was retained.
The image includes mapping and registry changes, so container recreation with
this overlay preserves them. This deployment is limited to the local lab.

Recreate using the same project and overlays (PowerShell):

```powershell
$env:N42_BGP_LAB_DEVICE_IDS = 'APPROVED_SIMULATOR_DEVICE_UUID'
docker compose --env-file C:/Projects/n42_vnpt/telecom-alert-correlation-n42/.env -p n42-pipeline -f C:/Projects/n42_vnpt/telecom-alert-correlation-n42/docker-compose.pipeline.yml -f C:/Projects/n42_vnpt/telecom-alert-correlation-n42/docker-compose.local-device-ui.yml -f C:/Projects/n42_vnpt/n42-bgp-worktree/N42-CICD/compose.bgp-lab.yml --profile rule up -d --no-deps --no-build app rule-worker
```

The clocksource selection is runtime state and should be checked after a WSL
restart; Ubuntu NTP was disabled persistently. Recheck clock/coverage before
another canary. Earlier blocked attempts below are retained as history.

Branch: `feature/N42-65-bgp-peer-down`, synchronized by fast-forward from
`origin/main` at `dfc5971`. Worktree keeps unrelated uncommitted lab changes intact.

## Implemented

- Anchored Cisco XRv `ROUTING-BGP-5-ADJCHANGE` adapter with explicit VRF, canonical
  peer IP and AS range validation. DOWN retains original reason; Admin. shutdown
  maps to administrative_shutdown. Other reasons remain unknown.
- Unsupported XRv messages become partial with BGP_PROFILE_UNSUPPORTED.
- XRv Up mapping requires `N42_BGP_XRV_UP_CONFIRMED=true`, default false. Set this
  consistently on normalization processes only after validating the deployed
  XRv profile's Up semantics. Setting this does not enable the rule.
- Synthetic payload tests exercise parser to mapping; input validation still
  requires trusted device identity, source time and safe coverage.

## Initial validation (historical)

Focused rule, mapping, registry, dispatcher and Cisco parser regression:
194 passed, 11 PostgreSQL tests skipped without N42_TEST_DB_DSN. Two additional
XRv raw payload cases passed afterward. Black and Flake8 passed on changed files.
This is synthetic evidence, not Cisco lab acceptance or end-to-end DB evidence.

## Original activation gates (historical; simulator results above)

1. Confirm actual XRv model/version, source/relay identity, clock and Up semantics.
2. Capture permitted lab DOWN longer than 30 seconds followed by Up. Existing
   six short interruptions establish only the no-alert case.
3. Run PostgreSQL tests against an isolated disposable database and UDP-to-alert
   acceptance including 29/30/31-second boundaries, restart, backlog and gaps.
4. Verify alert API, evidence/history, recovery and Link Flap regression.
5. Only after acceptance, permit BGP registry activation and enable the immutable
   revision with activation time; canary the approved source/profile.

## Earlier blocked Docker attempts on 2026-12-22 (historical)

- Docker PostgreSQL suite: 55 passed, 0 skipped, 2 dependency deprecation warnings.
  Tests created/dropped isolated databases on the existing PostgreSQL server.
- Registry now supports activation; rule remains disabled by default in seed config.
- Canary enabled BGP revision 1 on existing lab DB and transmitted actual UDP
  from simulator cisco001 to receiver. Profile: explicit synthetic lab
  BGP-5-ADJCHANGE, VRF bgp-canary, peers 192.0.2.65 and 192.0.2.66.
  DOWN followed by Established after nominal 45/50-second waits reached events.
- No BGP alert was created: Docker/WSL wall clock repeatedly moved backwards.
  Normalizer correctly entered unsafe coverage and blocked timer activation.
  WSL dmesg confirms repeated "Time jumped backwards" messages.
- BGP revision was disabled again, preserving activated_at. No coverage/cutoff
  was manually advanced. This canary is FAILED/BLOCKED, not acceptance.
- Device clock verification was renewed for four hours after comparing simulator
  and backend UTC. It must be reverified after stabilizing the WSL clock.
- Candidate mapping/registry files were copied into existing lab containers;
  they survive restart but must be included in an image build before recreation.
  No push or Git commit performed.

Next: stabilize host/WSL clock, open a new normalizer observation epoch, rerun
canary with a fresh peer after safe coverage. Observe active alert before sending
Established, then verify recovered state, evidence and alert HTTP endpoint.
Only then leave BGP enabled. XRv Up semantics remain unconfirmed by this
synthetic simulator acceptance.

Rollback of this unactivated adapter is a code rollback; after publication retain
activation time, alert evidence/history and audit when disabling the revision.
