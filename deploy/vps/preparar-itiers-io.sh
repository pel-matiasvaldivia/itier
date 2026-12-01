#!/usr/bin/env bash
# Prepara el stack de producción itiers.io como un stack INDEPENDIENTE en el mismo VPS
# que el de pymesenlinea.com.ar. Correlo UNA vez, dentro del clon nuevo (deploy/vps).
# No toca el stack existente: otro nombre de proyecto, otros puertos y secretos propios.
set -euo pipefail
cd "$(dirname "$0")"
[ -f .env ] && { echo "Ya existe .env aquí: no lo piso. Borralo si querés regenerarlo." >&2; exit 1; }
# Defensa: no correr dentro del directorio del stack que ya está andando.
if command -v docker >/dev/null && docker compose ls 2>/dev/null | grep -q "^itiers-vps"; then
  echo "Ya hay un proyecto itiers-vps corriendo." >&2; exit 1
fi
rnd() { openssl rand -base64 24 | tr -d "/+='" | cut -c1-24; }
cp .env.example .env
set_kv() {  # set_kv CLAVE VALOR  (reemplaza la línea CLAVE= o agrega al final)
  local v; v=$(printf '%s' "$2" | sed 's/[&|\\]/\\&/g')
  if grep -q "^$1=" .env; then sed -i "s|^$1=.*|$1=$v|" .env
  elif grep -q "^# $1=" .env; then sed -i "s|^# $1=.*|$1=$v|" .env
  else printf '%s=%s\n' "$1" "$2" >> .env; fi
}
# Identidad del stack (evita pisar itier-vps / itier-landing)
set_kv STACK_NAME itiers-vps
# Puertos del host (loopback; el túnel apunta a estos)
set_kv WEB_BIND 127.0.0.1;  set_kv ZBX_SERVER_BIND 127.0.0.1
set_kv GLPI_HTTP_PORT 9884; set_kv ZBX_WEB_PORT 9885; set_kv CONSOLE_PORT 9083
set_kv MESH_PORT 9886;      set_kv OPENWA_PORT 9002;  set_kv ZBX_SERVER_PORT 11051
# URLs públicas
set_kv ITIER_CONSOLE_PUBLIC_URL https://app.itiers.io
set_kv ITIER_PUBLIC_GLPI_URL    https://itsm.itiers.io
set_kv ITIER_ZBX_PUBLIC_URL     https://zabbix.itiers.io
set_kv ITIER_ZBX_TUNNEL_HOSTNAME zbx.itiers.io
set_kv MESH_HOSTNAME  mesh.itiers.io
set_kv ITIER_MESH_URL https://mesh.itiers.io
set_kv MESH_FRAME_ORIGINS https://app.itiers.io
set_kv MESH_NEW_ACCOUNTS true   # SOLO hasta crear tu cuenta admin; después false
# Secretos propios (nunca reusar los del stack actual)
set_kv POSTGRES_PASSWORD "$(rnd)"; set_kv ZABBIX_DB_PASSWORD "$(rnd)"
set_kv GLPI_DB_PASSWORD "$(rnd)";  set_kv GLPI_DB_ROOT_PASSWORD "$(rnd)"
set_kv ITIER_CONSOLE_SECRET "$(openssl rand -hex 32)"
ADMIN_PASS="$(rnd)"; set_kv ITIER_CONSOLE_ADMIN_PASSWORD "$ADMIN_PASS"
chmod 600 .env
# Landing: mismo patrón, en su carpeta
cat > ../../landing/.env <<L
STACK_NAME=itiers-landing
LANDING_BIND=127.0.0.1
LANDING_PORT=9082
L
echo "OK. .env generado. Admin de la consola: admin / $ADMIN_PASS  (cambiala en el primer login)."
echo "Faltan a mano en .env: ITIER_GLPI_*_TOKEN, ITIER_ZBX_TOKEN, ITIER_MESH_PASSWORD, SMTP/IMAP, claves VAPID,"
echo "ITIER_ZBX_SERVER_HOST, ITIER_CF_ACCESS_*, OPENWA_* (no reutilices los del stack actual)."
echo "Siguiente: docker compose up -d   y   (cd ../../landing && docker compose up -d)"
