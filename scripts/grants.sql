-- Monarch's access to the Kaiso Metrics database.
--
-- RUN THIS AGAINST THE `kaiso` DATABASE, as an administrator. It is not part of
-- Monarch's migrations and never can be: Monarch's own migrations run against
-- Monarch's database, and granting yourself rights is not something an
-- application does.
--
-- THE GRANT IS NOT READ-ONLY, and that is deliberate. Monarch has its own login
-- page, so it MINTS sessions (INSERT), slides the shared idle window (UPDATE) and
-- revokes on sign-out (DELETE). A SELECT-only role could not sign anyone in, and
-- would log people out of Monarch mid-task.
--
-- The minimal correct grant is therefore SELECT on the business tables plus
-- SELECT/INSERT/UPDATE/DELETE on `sessions` alone. Monarch cannot write a user, a
-- team or a proposal, and that is a database guarantee rather than a promise made
-- in code review.

-- 1. The role. Set a real password out of band; do not commit one.
--    CREATE ROLE monarch_reader WITH LOGIN PASSWORD '<from the secret store>';

GRANT CONNECT ON DATABASE kaiso TO monarch_reader;
GRANT USAGE ON SCHEMA public TO monarch_reader;

-- 2. Identity and business data: read only.
GRANT SELECT ON users, teams, proposals TO monarch_reader;

-- 3. The shared session store: Monarch is a participant in the login, so it
--    mints, slides and revokes sessions like Metrics does.
GRANT SELECT, INSERT, UPDATE, DELETE ON sessions TO monarch_reader;
GRANT USAGE, SELECT ON SEQUENCE sessions_id_seq TO monarch_reader;

-- 4. Nothing else, ever. No default privileges are granted on future tables:
--    a new table in Metrics should be invisible to Monarch until someone decides
--    otherwise.
ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON TABLES FROM monarch_reader;

-- ── Role rename — ALREADY APPLIED, 2026-09-15. Kept as the record of what ran ─
--
-- Do not re-run expecting an effect: no `hod` rows remain, and the snapshot table
-- below is CREATE TABLE IF NOT EXISTS, so both statements are now no-ops. Both
-- apps are deployed with code that carries `management`. See the README.
--
-- `hod` becomes `management` for this unit. Idempotent, and it takes a rollback
-- snapshot first, following the precedent of the earlier lead -> executive remap.
--
-- BOTH APPS MUST BE DEPLOYED TOGETHER when this runs: Metrics and Monarch read
-- the same column, and an app that does not know the new name falls back to its
-- narrowest navigation strip for everyone affected.
--
-- STATUS: both sides are now written. Monarch's auth.ROLES carries `management`,
-- and so does Metrics' (auth.ROLES, ROLE_LABELS, nav.STRIPS, is_management,
-- management_or_admin). Neither is deployed yet.
--
-- ORDER MATTERS, AND ONLY ONE ORDER IS SAFE:
--
--   1. deploy Metrics and Monarch, both carrying `management`
--   2. THEN run the UPDATE below
--
-- An app that knows only the NEW name degrades every still-`hod` account the
-- moment it is deployed, which is where those four accounts sit today in Monarch.
-- Running the UPDATE first instead would degrade them in Metrics, which is the
-- app they use daily. Deploying both first makes the window harmless: the code
-- is ready for a value the column does not carry yet, which costs nothing.
--
-- CREATE TABLE IF NOT EXISTS users_role_backup_pre_management AS
--   SELECT id, role, is_active FROM users;
-- UPDATE users SET role = 'management' WHERE role = 'hod';
