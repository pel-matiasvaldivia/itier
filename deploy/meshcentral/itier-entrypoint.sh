#!/bin/bash
# iTiers — escribe la config de MeshCentral en CADA arranque a partir de variables
# propias (no depende del modo dinámico del entrypoint oficial, que cambia entre
# versiones) y luego delega en el entrypoint oficial dejando la config como está.
set -eu

CONFIG_FILE="${CONFIG_FILE:-/opt/meshcentral/meshcentral-data/config.json}"
HOST="${MESH_HOSTNAME:-}"
if ! [[ "$HOST" =~ ^[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?$ ]] || [[ "$HOST" != *.* ]]; then
  echo "[iTiers] ERROR: MESH_HOSTNAME vacío o inválido ('$HOST'). Ej.: itier-mesh.pymesenlinea.com.ar" >&2
  exit 1
fi

NUEVAS="${MESH_NEW_ACCOUNTS:-false}"
case "${NUEVAS,,}" in true|false) NUEVAS="${NUEVAS,,}" ;; *) NUEVAS=false ;; esac

# Redes desde las que se confía en el X-Forwarded-* (el túnel llega por Docker/loopback).
TLS="${MESH_TLS_OFFLOAD:-172.16.0.0/12,127.0.0.1}"
if ! [[ "$TLS" =~ ^[0-9A-Fa-f.:/,]+$ ]]; then
  echo "[iTiers] ERROR: MESH_TLS_OFFLOAD inválido ('$TLS')" >&2
  exit 1
fi
TLS_JSON="[\"${TLS//,/\",\"}\"]"

# WebRTC: el navegador del técnico y el agente se conectan DIRECTO (P2P) cuando la red lo permite, sin pasar por el VPS ni
# Cloudflare: baja mucho la demora del escritorio/terminal cuando el equipo está lejos del servidor. Si no hay camino
# directo (NAT estricto, 4G), Mesh cae solo al relé por el servidor. MESH_WEBRTC=false lo apaga.
WEBRTC="${MESH_WEBRTC:-true}"
case "${WEBRTC,,}" in true|false) WEBRTC="${WEBRTC,,}" ;; *) WEBRTC=true ;; esac

# Orígenes que pueden EMBEBER MeshCentral en un iframe (la consola de iTiers): lista separada por
# comas o espacios, solo https://host[:puerto]. Vacío = no se permite embeber (X-Frame-Options).
FRAME_JSON=""
FRAME_RAW="${MESH_FRAME_ORIGINS:-}"
for o in ${FRAME_RAW//,/ }; do
  if ! [[ "$o" =~ ^https://[A-Za-z0-9.-]+(:[0-9]+)?$ ]]; then
    echo "[iTiers] ERROR: MESH_FRAME_ORIGINS inválido ('$o')" >&2
    exit 1
  fi
  FRAME_JSON+="${FRAME_JSON:+, }\"$o\""
done
FRAME_LINE=""
[ -n "$FRAME_JSON" ] && FRAME_LINE="\"allowedFramingOrigins\": [$FRAME_JSON],"

# Firma de los agentes de Windows. Sin esto Mesh los firma con un certificado autofirmado de su propio servidor y Windows 11
# con Smart App Control (o WDAC/AppLocker) los BLOQUEA. Dos caminos (ver deploy/vps/README.md → "Agente de Mesh firmado"):
#   1) Certificado exportable: copiar cert + clave + cadena en un solo PEM a meshcentral-data/agentsigningcert.pem (sin config).
#   2) Firma en la nube / token (el caso normal desde 2023): MESH_EXTERNAL_SIGNJOB=/ruta/al/script dentro del contenedor.
#      Mesh lo ejecuta con la ruta del .exe ya generado como único argumento y el script lo firma en el lugar.
SIGN_LINE=""
SIGNJOB="${MESH_EXTERNAL_SIGNJOB:-}"
if [ -n "$SIGNJOB" ]; then
  if ! [[ "$SIGNJOB" =~ ^/[A-Za-z0-9_./-]+$ ]] || [ ! -x "$SIGNJOB" ]; then
    echo "[iTiers] ERROR: MESH_EXTERNAL_SIGNJOB debe ser la ruta absoluta de un script ejecutable ('$SIGNJOB')" >&2
    exit 1
  fi
  SIGN_LINE="\"externalSignJob\": \"$SIGNJOB\","
fi

# Administradores que pueden gestionar TODOS los grupos de dispositivos (incluidos los que crea la cuenta de servicio de la
# consola: itier-api). Sin esto, un administrador de sitio NO tiene derechos sobre esos grupos y no puede agregarles usuarios
# ni asignar equipos. Lista de nombres de usuario de Mesh separados por comas o espacios; deben ser administradores completos.
MANAGE_LINE=""
MANAGE_JSON=""
MANAGE_RAW="${MESH_MANAGE_ALL_GROUPS:-}"
for u in ${MANAGE_RAW//,/ }; do
  if ! [[ "$u" =~ ^[A-Za-z0-9._@-]{1,64}$ ]]; then
    echo "[iTiers] ERROR: MESH_MANAGE_ALL_GROUPS inválido ('$u')" >&2
    exit 1
  fi
  MANAGE_JSON+="${MANAGE_JSON:+, }\"user//${u,,}\""
done
[ -n "$MANAGE_JSON" ] && MANAGE_LINE="\"managealldevicegroups\": [$MANAGE_JSON],"

# Marca iTiers en la pantalla de ingreso y en el encabezado (en vez de «MeshCentral»). MESH_BRAND=false lo apaga.
# Las imágenes viajan dentro de la imagen (deploy/meshcentral/brand); se copian a meshcentral-data en cada arranque.
BRAND="${MESH_BRAND:-true}"
case "${BRAND,,}" in true|false) BRAND="${BRAND,,}" ;; *) BRAND=true ;; esac
BRAND_LINES=""
BRAND_SRC="/opt/meshcentral/itier-brand"
if [ "$BRAND" = true ] && [ -f "$BRAND_SRC/itiers-login.png" ] && [ -f "$BRAND_SRC/itiers-fondo.jpg" ]; then
  mkdir -p "$(dirname "$CONFIG_FILE")"
  cp -f "$BRAND_SRC/itiers-login.png" "$BRAND_SRC/itiers-fondo.jpg" "$(dirname "$CONFIG_FILE")/"
  BRAND_LINES='"title": "iTiers",
      "title2": "tu aliado en tecnología",
      "loginPicture": "itiers-login.png",
      "welcomePicture": "itiers-fondo.jpg",
      "welcomePictureFullScreen": true,
      "footer": "iTiers · tu aliado en tecnología",'
fi

mkdir -p "$(dirname "$CONFIG_FILE")"
cat > "$CONFIG_FILE" <<JSON
{
  "settings": {
    "cert": "$HOST",
    "port": 4430,
    "aliasPort": 443,
    "redirPort": 0,
    "mpsPort": 0,
    "tlsOffload": $TLS_JSON,
    "WANonly": true,
    "agentPing": 60,
    "SelfUpdate": false,
    "AllowFraming": false,
    "WebRTC": $WEBRTC,
    $FRAME_LINE
    $SIGN_LINE
    $MANAGE_LINE
    "plugins": { "enabled": false }
  },
  "domains": {
    "": {
      "certUrl": "$HOST:443",
      $BRAND_LINES
      "NewAccounts": $NUEVAS,
      "minify": true,
      "localSessionRecording": true
    }
  }
}
JSON
echo "[iTiers] config escrita: host=$HOST puerto=4430 (público 443, TLS lo termina Cloudflare) cuentasNuevas=$NUEVAS webrtc=$WEBRTC embeber=${FRAME_JSON:-no} adminGrupos=${MANAGE_JSON:-no} marca=${BRAND}"

export DYNAMIC_CONFIG=false   # el entrypoint oficial deja esta config tal cual
exec /bin/bash /opt/meshcentral/entrypoint.sh "$@"
