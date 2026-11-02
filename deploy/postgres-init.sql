-- Runs once when the Postgres volume is first created.
CREATE EXTENSION IF NOT EXISTS vector;
-- separate database for the test suite (make test-pg), so tests never touch real data
CREATE DATABASE atlas_test OWNER atlas;
\c atlas_test
CREATE EXTENSION IF NOT EXISTS vector;
