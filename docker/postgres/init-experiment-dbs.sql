-- Laboratory databases for Experiments 005–007 (provider + consumer + downstream).
-- Applied only on fresh Postgres volume init.
CREATE DATABASE experiments_provider;
GRANT ALL PRIVILEGES ON DATABASE experiments_provider TO experiments;
CREATE DATABASE experiments_consumer;
GRANT ALL PRIVILEGES ON DATABASE experiments_consumer TO experiments;
CREATE DATABASE experiments_downstream;
GRANT ALL PRIVILEGES ON DATABASE experiments_downstream TO experiments;
