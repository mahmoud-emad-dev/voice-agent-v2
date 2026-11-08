-- Roles and privileges of the application database. Run once per deployment by the
-- PostgreSQL superuser. First, at cluster level:
--   CREATE ROLE vagent_migrate LOGIN;               -- owns the schema, runs migrations
--   CREATE ROLE vagent LOGIN CONNECTION LIMIT 12;   -- the service: rows only, no DDL
--   CREATE DATABASE vagent OWNER vagent_migrate;
-- then this file, connected to that database (psql -d vagent -f postgres-setup.sql).
-- The service role owns nothing and is not a superuser, so row-level security applies to it.
DO $$
BEGIN
  EXECUTE format('REVOKE ALL ON DATABASE %I FROM PUBLIC', current_database());
  EXECUTE format('GRANT CONNECT ON DATABASE %I TO vagent', current_database());
END $$;
ALTER SCHEMA public OWNER TO vagent_migrate;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO vagent;
-- Every table and sequence a migration creates is usable by the service, with no grant in
-- the migrations themselves.
ALTER DEFAULT PRIVILEGES FOR ROLE vagent_migrate IN SCHEMA public
  GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO vagent;
ALTER DEFAULT PRIVILEGES FOR ROLE vagent_migrate IN SCHEMA public
  GRANT USAGE, SELECT ON SEQUENCES TO vagent;
