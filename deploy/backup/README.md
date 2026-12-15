# Servidor de backup de iTiers (B1)

Servicio que da de alta **clientes** y **equipos** de backup con **Kopia** y deja el estado listo para la consola.
Diseño y decisiones: `docs/adr/ADR-0012-backup-con-kopia.md` · hoja de ruta: `docs/10-hoja-de-ruta-brechas.md` (etapa B1).

> **Estado:** el servicio está probado con Kopia real en Linux y almacenamiento en **disco local** (`test_backupd.py`, 34 comprobaciones).
> **No probado todavía:** la imagen de contenedor (la construye el CI), almacenamiento S3 y bloqueo de objetos, equipos Windows (B2), la conectividad por
> Cloudflare (ver `docs/11-guia-laboratorio-kopia-windows.md`) y la integración con la consola (B3). No lo uses con datos de un cliente real todavía.

## Qué hace
- **Un repositorio de Kopia por cliente**, cifrado, con su propia clave y su propio **servidor** (un puerto por cliente, desde `BACKUP_PORT_BASE`).
- **Un usuario por equipo** (`equipo@cliente`) con su propia clave. Los equipos **no tienen** las credenciales del almacenamiento.
- **Permisos endurecidos** (lo que mostró el laboratorio): cada equipo puede **crear** copias pero **no borrarlas** ni cambiar su retención; solo el servicio vence copias y hace el mantenimiento (diario, a las `BACKUP_MAINTENANCE_HOUR`).
- **Usuario de solo lectura por cliente** (`monitor`) para que la consola lea el estado de las copias.
- **Retención global por defecto**: 10 últimas, 7 diarias, 4 semanales y 12 mensuales, compresión zstd.
- Reinicia solo los servidores si se caen y los levanta al arrancar.

## Instalación (en un servidor APARTE del VPS principal)
```bash
cd deploy/backup && cp .env.example .env     # completar BACKUPD_TOKEN y BACKUP_PUBLIC_HOST
docker compose up -d
docker compose logs backupd | grep Huella     # huella del certificado de la API (la consola la fija)
```
- **Firewall:** abrí el rango `51600-51699/tcp` a los equipos, y la API (`8443/tcp`) **solo** a la IP de la consola (`BACKUPD_PUBLISH`).
- **DNS:** `BACKUP_PUBLIC_HOST` apunta a este servidor **sin proxy de Cloudflare** si publicás los puertos directo (el tráfico es gRPC; si pasa por Cloudflare Tunnel es una prueba pendiente, W3).
- **Respaldo del propio servidor:** el volumen `backup_data` contiene los repositorios (con disco local), las **claves** y la configuración. Respaldalo; sin él no hay forma de recuperar nada.

## API (token en `Authorization: Bearer …`, TLS con certificado propio)
| Método y ruta | Qué hace |
|---|---|
| `GET /salud` | Sin token; para el healthcheck |
| `GET /clientes` | Clientes, puertos y cantidad de equipos |
| `PUT /clientes/{slug}` | Crea el cliente (idempotente). **Devuelve `clave_repo` una sola vez**: guardala cifrada en la consola |
| `POST /clientes/{slug}/equipos` `{"equipo":"pc-01","renovar":false}` | Crea el usuario del equipo y devuelve URL, huella, usuario, host y **clave (una vez)** |
| `DELETE /clientes/{slug}/equipos/{equipo}` | Revoca al equipo (sus copias quedan hasta vencer) |
| `GET /clientes/{slug}/estado` | Por equipo: última copia, tamaño, fallos y horas desde la última; y los equipos **sin copias** |
| `POST /clientes/{slug}/mantenimiento` | Vence copias y corre el mantenimiento ya |

Nombres: `slug` y `equipo` en minúsculas, números y guiones. El equipo se conecta con `kopia repository connect server --url … --server-cert-fingerprint … --override-username=<equipo> --override-hostname=<slug> --enable-actions`.

## Claves: cómo no perder los datos
- La clave del repositorio de cada cliente **no se puede recuperar** si se pierde: los datos están cifrados de extremo a extremo.
- `PUT /clientes/{slug}` la muestra una sola vez; además `docker compose exec backupd python3 /opt/itier/backupd.py exportar-claves <slug>` la vuelve a mostrar (solo quien tiene acceso al servidor). **Guardala cifrada en un segundo lugar** (la consola lo hará en B3).
- Los secretos del servicio están en `/data/secretos/<slug>.json` (permiso 0600).

## Almacenamiento en la nube (⚠ sin probar)
Con `BACKUP_S3_BUCKET` y las claves, cada cliente usa el prefijo `<slug>/` del bucket. Si el bucket admite **bloqueo de objetos**, `BACKUP_S3_RETENTION_MODE` y `BACKUP_S3_RETENTION_PERIOD`
hacen que ni un administrador comprometido pueda borrar copias antes de su vencimiento (punto 7 del ADR: verificar en el laboratorio `W5`).

## Pruebas
```bash
KOPIA=/ruta/a/kopia ./lab/probar-servidor.sh      # el servidor de Kopia y sus permisos (20 comprobaciones)
KOPIA=/ruta/a/kopia python3 test_backupd.py        # este servicio de punta a punta (34 comprobaciones)
```

## Límites conocidos
- **Sin cuotas:** un equipo comprometido no puede borrar, pero sí llenar el almacenamiento. Hay que vigilar el crecimiento (B3).
- **Los datos pasan por este servidor:** dimensionar ancho de banda, CPU y disco según los equipos. Un servidor por muchos clientes grandes puede quedar chico.
- Un proceso de Kopia por cliente: unos cientos de clientes ya piden otro diseño.
- **La API de administración no tiene límite de intentos**: protegela con firewall y un token largo.
