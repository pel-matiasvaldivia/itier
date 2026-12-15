#!/usr/bin/env bash
# iTiers · Laboratorio B0 de backup con Kopia — prueba del SERVIDOR DE REPOSITORIO (ver docs/adr/ADR-0012-backup-con-kopia.md).
# Levanta, en una carpeta temporal y con almacenamiento en disco local, un servidor de repositorio de Kopia con TLS, dos
# «equipos» cliente y un usuario de solo lectura para la consola, y comprueba lo que el ADR necesita saber:
# aislamiento, deduplicación, qué puede y qué NO puede hacer un equipo comprometido, mantenimiento y restauración.
# NO prueba Windows/VSS, Cloudflare, ni almacenamiento en la nube: eso queda para el laboratorio con equipos reales.
#
# Uso:  KOPIA=/ruta/a/kopia ./probar-servidor.sh        (Kopia v0.23.x; PUERTO=51515 por defecto)
set -u
KOPIA="${KOPIA:-kopia}"; PUERTO="${PUERTO:-51515}"
command -v "$KOPIA" >/dev/null 2>&1 || [ -x "$KOPIA" ] || { echo "No encuentro kopia (definí KOPIA=/ruta/a/kopia)"; exit 2; }
export KOPIA_CHECK_FOR_UPDATES=false
LAB=$(mktemp -d /tmp/itier-kopia-lab.XXXXXX); fallas=0; SRV_PID=""
trap '[ -n "$SRV_PID" ] && kill "$SRV_PID" 2>/dev/null; rm -rf "$LAB"' EXIT
mkdir -p "$LAB"/{repo,srvcfg,cache,f1,f2,rest}
PW_REPO="repo-pass-LAB-123"; PW_CTL="ctl-pass-LAB"; URL="https://127.0.0.1:$PUERTO"

ok()    { echo "  ok   $1"; }
falla() { echo " FALLA $1  <<< ${2:-}"; fallas=$((fallas+1)); }
check() { if [ "$2" = 0 ]; then ok "$1"; else falla "$1" "${3:-}"; fi; }
srv()  { KOPIA_PASSWORD="$PW_REPO" KOPIA_CACHE_DIRECTORY="$LAB/cache/srv" "$KOPIA" --config-file="$LAB/srvcfg/repo.config" --log-dir="$LAB/srvcfg/logs" "$@"; }
cli()  { local n=$1; shift; KOPIA_CACHE_DIRECTORY="$LAB/cache/$n" "$KOPIA" --config-file="$LAB/$n.config" --log-dir="$LAB/$n.logs" "$@"; }
refrescar() { srv server refresh --address="$URL" --server-cert-fingerprint="$FP" --server-control-username=control --server-control-password="$PW_CTL" >/dev/null 2>&1; sleep 2; }
conectar() { cli "$1" repository connect server --url="$URL" --server-cert-fingerprint="$FP" --override-username="$2" --override-hostname="$3" --password="$4" >/dev/null 2>&1; }

echo "== Repositorio, usuarios y servidor"
srv repository create filesystem --path "$LAB/repo" >/dev/null 2>&1; check "crea el repositorio cifrado" $?
srv server acl enable >/dev/null 2>&1; check "activa los permisos (ACL)" $?
srv server user add pc1@clientea --user-password pw-pc1 >/dev/null 2>&1; srv server user add pc2@clientea --user-password pw-pc2 >/dev/null 2>&1
srv server user add monitor@consola --user-password pw-mon >/dev/null 2>&1
srv server acl add --user "monitor@consola" --access READ --target type=snapshot >/dev/null 2>&1
KOPIA_PASSWORD="$PW_REPO" KOPIA_SERVER_CONTROL_PASSWORD="$PW_CTL" KOPIA_CACHE_DIRECTORY="$LAB/cache/srv" nohup "$KOPIA" --config-file="$LAB/srvcfg/repo.config" --log-dir="$LAB/srvcfg/logs" \
  server start --tls-generate-cert --tls-cert-file="$LAB/srv.cert" --tls-key-file="$LAB/srv.key" --address="127.0.0.1:$PUERTO" --server-control-username=control >"$LAB/server.log" 2>&1 &
SRV_PID=$!; sleep 6
FP=$(openssl x509 -in "$LAB/srv.cert" -noout -fingerprint -sha256 2>/dev/null | sed 's/://g' | cut -f2 -d= | tr 'A-F' 'a-f')
[ -n "$FP" ]; check "el servidor arranca con TLS y da la huella del certificado" $? "$(tail -3 "$LAB/server.log")"
conectar 1 pc1 clientea pw-pc1; check "el equipo pc1 se conecta con su usuario" $?
conectar 2 pc2 clientea pw-pc2; check "el equipo pc2 se conecta con su usuario" $?
conectar m monitor consola pw-mon; check "la consola se conecta como usuario de lectura" $?

echo "== Copia, deduplicación y aislamiento"
head -c 3000000 /dev/urandom > "$LAB/f1/informe.bin"; cp "$LAB/f1/informe.bin" "$LAB/f2/copia.bin"; echo uno > "$LAB/f1/n.txt"; echo dos > "$LAB/f2/n.txt"
cli 1 snapshot create "$LAB/f1" >/dev/null 2>&1; check "pc1 hace su copia" $?
cli 2 snapshot create "$LAB/f2" >/dev/null 2>&1; check "pc2 hace su copia" $?
KB=$(du -sk "$LAB/repo" | cut -f1); [ "$KB" -lt 4500 ]; check "el mismo archivo de 3 MB en dos equipos se guarda una sola vez (repositorio: ${KB} KB)" $?
[ "$(cli 1 snapshot list --all 2>&1 | grep -c 'pc2@')" = 0 ]; check "pc1 NO ve las copias de pc2" $?

echo "== Un equipo comprometido: permisos por defecto de Kopia (HALLAZGO)"
cli 1 snapshot create "$LAB/f1" >/dev/null 2>&1
ID=$(cli 1 snapshot list --json 2>/dev/null | python3 -c "import sys,json;d=json.load(sys.stdin);print(d[-1]['id'])")
cli 1 snapshot delete "$ID" --delete >/dev/null 2>&1
if cli 1 snapshot list --json 2>/dev/null | grep -q "$ID"; then echo "  info  con los permisos por defecto pc1 NO pudo borrar"; else echo "  info  con los permisos por defecto pc1 SÍ puede borrar sus propias copias y cambiar su retención"; fi

echo "== Endurecer: copias propias en APPEND y políticas propias en solo lectura"
R1=$(srv server acl list 2>&1 | grep "access:FULL" | grep "type=snapshot" | sed 's/^id:\([0-9a-f]*\).*/\1/')
R2=$(srv server acl list 2>&1 | grep "access:FULL" | grep "type=policy" | sed 's/^id:\([0-9a-f]*\).*/\1/')
srv server acl remove "$R1" --delete >/dev/null 2>&1; srv server acl remove "$R2" --delete >/dev/null 2>&1
srv server acl add --user "*@*" --access APPEND --target type=snapshot,hostname=OWN_HOST,username=OWN_USER >/dev/null 2>&1
srv server acl add --user "*@*" --access READ --target type=policy,hostname=OWN_HOST,username=OWN_USER >/dev/null 2>&1
refrescar
echo "v2" >> "$LAB/f1/n.txt"
cli 1 snapshot create "$LAB/f1" >/dev/null 2>&1; check "pc1 sigue pudiendo respaldar" $?
ID=$(cli 1 snapshot list --json 2>/dev/null | python3 -c "import sys,json;d=json.load(sys.stdin);print(d[-1]['id'])")
SAL=$(cli 1 snapshot delete "$ID" --delete 2>&1); echo "$SAL" | grep -qi "access denied"; check "pc1 NO puede borrar copias (access denied)" $? "$SAL"
SAL=$(cli 1 policy set "$LAB/f1" --keep-latest=1 2>&1); echo "$SAL" | grep -qi "access denied"; check "pc1 NO puede bajar su retención (access denied)" $? "$SAL"
SAL=$(cli 1 maintenance run --full 2>&1); echo "$SAL" | grep -qi "direct repository"; check "pc1 NO puede correr el mantenimiento" $? "$SAL"
cli 1 policy show "$LAB/f1" >/dev/null 2>&1; check "pc1 SÍ puede leer su política" $?

echo "== Restauración y mantenimiento del lado del servidor"
S=$(cli 1 snapshot list --json 2>/dev/null | python3 -c "import sys,json;d=json.load(sys.stdin);print(d[-1]['id'])")
cli 1 snapshot restore "$S" "$LAB/rest" >/dev/null 2>&1; diff -r "$LAB/f1" "$LAB/rest" >/dev/null 2>&1; check "la restauración es idéntica al original" $?
srv snapshot expire --all --delete >/dev/null 2>&1; check "el servidor vence copias según su política" $?
srv maintenance run --full >/dev/null 2>&1; check "el servidor corre el mantenimiento completo" $?

echo "== La consola mira el estado (solo lectura)"
cli m snapshot list --all --json > "$LAB/todo.json" 2>/dev/null
python3 - "$LAB/todo.json" <<'PY'
import json, sys
try:
    d = json.load(open(sys.argv[1]))
    quien = {s["source"]["userName"] + "@" + s["source"]["host"] for s in d}
    sys.exit(0 if {"pc1@clientea", "pc2@clientea"} <= quien else 1)
except Exception:
    sys.exit(1)
PY
check "el usuario de lectura lista las copias de todos los equipos (fecha, tamaño, fallos) en JSON" $?
SAL=$(cli m snapshot delete "$ID" --delete 2>&1); echo "$SAL" | grep -qi "denied\|not found\|no snapshot"; check "ese usuario no puede borrar copias ajenas" $? "$SAL"

echo; [ "$fallas" = 0 ] && echo "RESULTADO: TODO OK" || echo "RESULTADO: $fallas FALLAS"; exit $((fallas>0))
