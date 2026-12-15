# iTiers — servicio de backup (backupd + Kopia). Ver docs/adr/ADR-0012-backup-con-kopia.md y deploy/backup/README.md.
# Kopia se compila desde su código fuente oficial con la versión FIJADA: así no se depende de un binario suelto ni de un `latest`.
# Para actualizar, subí KOPIA_VERSION, corré deploy/backup/lab/probar-servidor.sh y test_backupd.py, y dejá que build-backup.yml publique.
FROM golang:1.25-bookworm AS kopia
ARG KOPIA_VERSION=v0.23.1
RUN GOBIN=/out CGO_ENABLED=0 go install github.com/kopia/kopia@${KOPIA_VERSION}

FROM debian:bookworm-slim
ARG KOPIA_VERSION=v0.23.1
RUN apt-get update \
 && apt-get install -y --no-install-recommends python3 openssl ca-certificates tini \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --system --uid 10001 --home-dir /data itier \
 && mkdir -p /data && chown itier /data
COPY --from=kopia /out/kopia /usr/local/bin/kopia
COPY backupd.py /opt/itier/backupd.py
USER itier
ENV BACKUPD_DATA=/data KOPIA=/usr/local/bin/kopia
VOLUME /data
EXPOSE 8443
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
  CMD python3 -c "import ssl,urllib.request as u;c=ssl.create_default_context();c.check_hostname=False;c.verify_mode=ssl.CERT_NONE;u.urlopen('https://127.0.0.1:8443/salud',context=c,timeout=4)" || exit 1
ENTRYPOINT ["/usr/bin/tini", "--", "python3", "/opt/itier/backupd.py", "servir"]
LABEL org.opencontainers.image.title="itier-backup" \
      org.opencontainers.image.description="Servicio de backup de iTiers: servidores de repositorio de Kopia por cliente" \
      org.opencontainers.image.source="https://github.com/pel-matiasvaldivia/itier" \
      itier.kopia.version="${KOPIA_VERSION}"
