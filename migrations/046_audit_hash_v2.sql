-- 046_audit_hash_version — Record which preimage an audit row was hashed with.
--
-- Upgrade behaviour for existing installs:
--   * audit_log stays append-only. This migration does not UPDATE or DELETE any
--     audit row, and it does not recompute any hash.
--   * hash_version defaults to 1, so every row already in the table is labelled
--     as the legacy chain. PostgreSQL stores that constant default without
--     rewriting the heap. v1 preimage (unchanged):
--       action | resource_type | resource_id | payload_json | prev_hash
--   * Those v1 rows are a closed per-tenant chain. Nothing new is appended to them.
--   * The first row the application writes after this migration, for each
--     organisation, starts a fresh v2 chain. Its prev_hash is
--     SHA-256(length_prefix("astra.audit.v2-genesis") || length_prefix(org_id)),
--     not the v1 head. Later v2 rows link only to earlier v2 rows of that org.
--   * v2 preimage is length-prefixed, in order:
--       org_id, actor, created_at, action, resource_type, resource_id,
--       payload_json, prev_hash
--   * Verify both chains with scripts/verify_audit_chain.py. A break in either
--     chain is reported on its own and fails the process.

ALTER TABLE audit_log
  ADD COLUMN IF NOT EXISTS hash_version SMALLINT NOT NULL DEFAULT 1;

COMMENT ON COLUMN audit_log.hash_version IS
  '1 = closed legacy preimage (action|resource_type|resource_id|payload|prev_hash). 2 = length-prefixed preimage covering org_id, actor, created_at, action, resource_type, resource_id, payload, prev_hash. v2 chains start at a per-tenant genesis and never link to a v1 hash.';

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint WHERE conname = 'audit_log_hash_version_known'
  ) THEN
    ALTER TABLE audit_log
      ADD CONSTRAINT audit_log_hash_version_known
      CHECK (hash_version IN (1, 2));
  END IF;
END $$;

-- Tail lookup for the open v2 chain. v1 rows stay in the existing org indexes.
CREATE INDEX IF NOT EXISTS idx_audit_log_org_hash_version
  ON audit_log (org_id, hash_version, created_at DESC, id DESC);
