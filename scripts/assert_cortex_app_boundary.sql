-- Fail unless cortex_app is an unprivileged login that owns no tables.
-- Superuser, BYPASSRLS, CREATEROLE, or CREATEDB would let the API role
-- bypass RLS or rewrite the append-only audit log. Table ownership would
-- let it change grants even when those attributes are off.
\set ON_ERROR_STOP on

SELECT rolsuper, rolbypassrls, rolcreaterole, rolcreatedb
FROM pg_roles
WHERE rolname = 'cortex_app';

SELECT n.nspname AS schema_name, c.relname AS table_name
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
JOIN pg_roles r ON r.oid = c.relowner
WHERE r.rolname = 'cortex_app'
  AND c.relkind IN ('r', 'p');

DO $$
DECLARE
  role_row pg_roles%ROWTYPE;
  owned_tables bigint;
BEGIN
  SELECT * INTO role_row FROM pg_roles WHERE rolname = 'cortex_app';
  IF NOT FOUND THEN
    RAISE EXCEPTION 'cortex_app role is missing';
  END IF;
  IF role_row.rolsuper OR role_row.rolbypassrls
     OR role_row.rolcreaterole OR role_row.rolcreatedb THEN
    RAISE EXCEPTION
      'cortex_app is privileged (rolsuper=%, rolbypassrls=%, rolcreaterole=%, rolcreatedb=%)',
      role_row.rolsuper, role_row.rolbypassrls, role_row.rolcreaterole, role_row.rolcreatedb;
  END IF;
  SELECT count(*) INTO owned_tables
  FROM pg_class c
  JOIN pg_roles r ON r.oid = c.relowner
  WHERE r.rolname = 'cortex_app'
    AND c.relkind IN ('r', 'p');
  IF owned_tables <> 0 THEN
    RAISE EXCEPTION 'cortex_app owns % tables', owned_tables;
  END IF;
END $$;
