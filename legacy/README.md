# Inherited Cortex modules

These files are the operational Cortex surfaces that Astra GRC Community Edition
does not mount. They were moved here without edits. `legacy/` is not a Python
package and is excluded from the API and frontend images.

The learning loop (scenarios, stakeholder agent, grading, debrief) stays in
`api/`, `core/`, and `frontend/src/`.

## Tables for a 1.2 follow-up

Migrations are checksum-locked and were not changed. These tables are written
only by the code in this directory:

- `human_review_pending`
- `human_review_reviewed`
- `human_review_ingestion_pending`

`findings` and `assessment_results` stay. The organisation profile and
`core/gaps.py` still read or write them. Connector tables from the old Shasta
and Microsoft modules were already dropped by migration 018.
