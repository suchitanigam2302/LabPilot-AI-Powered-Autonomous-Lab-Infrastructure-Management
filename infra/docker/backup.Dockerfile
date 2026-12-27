# The same PostgreSQL version as the server, because pg_dump refuses newer ones.
FROM postgres:18
RUN apt-get update && apt-get install -y --no-install-recommends age && rm -rf /var/lib/apt/lists/*
COPY --chmod=755 infra/backup/backup.sh /usr/local/bin/backup
USER postgres
ENTRYPOINT ["backup"]
