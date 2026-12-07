#!/bin/sh
# Local development only: user and password are both "p2v2". Never reuse outside this machine.
# The image creates POSTGRES_DB (p2v2) itself; this adds the test database next to it.
set -e
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres <<-SQL
	CREATE DATABASE p2v2_test OWNER p2v2;
SQL
