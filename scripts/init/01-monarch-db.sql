-- Development bootstrap ONLY. Runs once, on a brand-new postgres volume.
--
-- In the real deployment the server already exists as part of the Metrics stack
-- and both databases are provisioned by whoever owns it. Nothing here is the
-- production provisioning story - see scripts/grants.sql for the part that is.
--
-- POSTGRES_DB in .env creates one database; this adds the other, so a developer
-- gets both sides of the two-database split without hand-provisioning.

CREATE DATABASE monarch;
CREATE DATABASE kaiso;
