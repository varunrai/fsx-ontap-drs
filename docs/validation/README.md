# Validation evidence log

`GAPS.md`, `REVIEW.md` and `TEST-PLAN.md` are the evidence log of the lab validation that was done
**before** this repository was created and restructured. The solution was exercised in two AWS accounts
(drills, a real recovery including a network partition with the old source still running, failback,
iSCSI path loss and FSxN HA failover).

| File | Contents |
|---|---|
| [GAPS.md](./GAPS.md) | Every identified gap (`G-xx`) with severity, status and the evidence that closed it, plus open customer questions |
| [REVIEW.md](./REVIEW.md) | Design review, code bugs (`B-xx`, `A-xx`), lab findings (`L-xx`) and pending items (`P-xx`) |
| [TEST-PLAN.md](./TEST-PLAN.md) | Test status table (`T-xx`), the procedures and the results log |

Notes for readers:

- The IDs (`G-`, `L-`, `B-`, `A-`, `P-`, `T-`) are **lab-internal references**. They are stable names for
  findings, used across the docs and in code comments; they are not tickets in this repository.
- The logs record history. Paths and commands in them are as they were during validation (for example
  `lambda/`, `terraform/`, `guest/`); the current layout is in the [README](../../README.md#layout) and the
  current commands are in [onboarding.md](../onboarding.md) and [lab-guide.md](../lab-guide.md).
- Account ids and instance ids in the logs are placeholders.
- The refactor into modules and examples changed Terraform variable and output names. The post-refactor lab
  validation (a drill, a recovery, a clean teardown) is **pending**. Its record will be added as
  `revalidation-2026-11.md` in this folder. Until it exists, treat the logs as evidence for the design and
  the code at the time, not for the refactored repository.
