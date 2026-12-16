# ADR-0012 — Backup de equipos con Kopia (servidor de repositorio, agente por equipo)

- Estado: **propuesta** · B0 (laboratorio) hecho **en parte**: el servidor de repositorio se probó en Linux con Kopia v0.23.1 (ver «Resultados de B0»). Falta Windows/VSS, conectividad por Cloudflare, nube y restauración con equipos reales. Nada está integrado todavía en el producto.

## Contexto
Frente a suites de MSP como Kaseya (Datto Endpoint Backup, SaaS Protection, BCDR), iTiers no ofrece **ningún backup**.
Es lo que el cliente más pide y lo que más pesa cuando algo sale mal (ransomware, equipo robado o roto, borrado por error).
No conviene construir un motor de backup propio: se adopta una herramienta abierta y se integra.

## Decisión
Usar **Kopia** (https://kopia.io) como motor de backup de archivos y carpetas de los equipos Windows.
Datos verificados en su documentación y repositorio:
- Licencia **Apache 2.0** (uso comercial permitido).
- Instantáneas **incrementales** con **deduplicación** entre archivos y entre equipos del mismo repositorio, **compresión**
  (zstd, s2, pgzip) y **cifrado de extremo a extremo** con clave del usuario.
- Almacenamiento en **S3 y compatibles, Azure, Backblaze B2, Google Cloud, WebDAV, SFTP** o disco local; y modo **servidor de
  repositorio** para que varias máquinas compartan un repositorio.
- **Servidor de repositorio con usuarios `usuario@equipo` y ACL** (`READ`, `APPEND` —puede escribir pero no borrar—, `FULL`).
  Requiere TLS (gRPC); detrás de un proxy inverso hace falta nginx ≥ 1.16 y certificado.
- **Políticas** por equipo/carpeta (frecuencia, exclusiones, retención, compresión) y mantenimiento automático del repositorio.
- Restaurar: archivos sueltos, una instantánea completa o **montarla como disco**.
- En Windows, los archivos abiertos se copian con una **instantánea VSS lanzada por acciones previas/posteriores** (script
  PowerShell que su documentación incluye como ejemplo); no es una función nativa.

### Arquitectura propuesta
```
 Equipo Windows (cliente Kopia)  ──TLS/gRPC──▶  Servidor de repositorio (un repositorio POR CLIENTE)  ──▶  Almacenamiento
   usuario: <equipo>@<cliente>                    ACL: clientes = APPEND                                    (S3/B2/…, cifrado,
   política: diaria, zstd, VSS                    mantenimiento y borrado: solo el servidor                  idealmente con retención)
```
1. **Un repositorio por cliente**, con su propia clave de cifrado y su propio bucket o prefijo: aislamiento, costo imputable y
   baja limpia.
2. **Los equipos no guardan credenciales del almacenamiento**: se autentican contra el servidor con un usuario propio y solo
   pueden **agregar** (ACL `APPEND`). Un ransomware en un equipo no puede borrar los backups. **Los permisos por defecto de Kopia NO
   alcanzan** (ver «Resultados de B0»): hay que cambiar dos reglas.
3. **Retención y mantenimiento los ejecuta el servidor**, no los equipos.
4. **La clave del repositorio se guarda cifrada en la consola** (igual que los demás secretos) y se documenta el
   procedimiento de recuperación: si se pierde la clave, los datos no se pueden recuperar.
5. **La consola** muestra por equipo el último backup, su tamaño y los errores, y abre un ticket si un equipo pasa más de N horas
   sin respaldar (se reutiliza el vigía de caídas). Se apoya en la API del modo servidor.
6. **Servidor de backup separado del VPS principal**: en este modo el tráfico de datos pasa por el servidor, así que no
   conviene que compita con GLPI, Zabbix y Mesh.

## Alternativas descartadas
- **Credenciales del almacenamiento en cada equipo** (Kopia directo al bucket): un equipo comprometido puede borrar todos los backups.
- **Motor propio:** costo y riesgo desproporcionados.
- **Revender una solución de terceros** (Acronis, Veeam, Datto): sigue siendo válida para lo que Kopia **no** cubre (ver Límites).
  No se descarta; se ofrece como segunda línea de producto.

## Límites (lo que Kopia no resuelve)
- **No es backup de imagen del sistema.** Restaura archivos y carpetas, no una máquina completa de un solo paso. Para un equipo
  roto se **reinstala Windows con el despliegue desatendido de iTiers (Ventoy/PXE) y se restauran los datos**.
- **No respalda Microsoft 365 ni Google Workspace** (correo, OneDrive, Teams): es otra línea de trabajo (SaaS), pendiente de definir.
- **No es BCDR:** no virtualiza un servidor caído. Para servidores críticos hay que evaluar otra herramienta.
- **VSS por script:** hay que validar su comportamiento en Windows 11 y en servidores antes de prometerlo.
- **Bases de datos:** necesitan volcado previo (acción previa); no se respalda el archivo vivo.

## A verificar en el laboratorio (etapa B0) antes de aceptar esta decisión
1. Instalación y política en Windows 11 con VSS; tiempo y tamaño de una primera copia y de una incremental.
2. Servidor de repositorio con ACL `APPEND`: confirmar que un cliente **no puede borrar** y que el mantenimiento corre en el servidor.
3. **Conectividad:** si el gRPC de Kopia pasa por Cloudflare Tunnel (requiere HTTP/2 hacia el origen) o si hace falta publicar un
   puerto con DNS sin proxy y firewall; y desde la LAN del cliente.
4. **Rendimiento:** carga del servidor con varios equipos a la vez y límite de ancho de banda en el equipo para no saturar el enlace.
5. **Restauración real:** archivo suelto, carpeta, equipo reinstalado por PXE + restauración, y prueba de clave perdida.
6. **API del servidor:** qué datos entrega (últimos backups, errores) para la pantalla de la consola.
7. **Inmutabilidad:** si el almacenamiento elegido admite retención/bloqueo de objetos y cómo se configura desde Kopia.

## Consecuencias
- Nueva pieza a operar: servidor de backup y almacenamiento (costo por cliente que hay que trasladar al precio).
- Se ofrece como **servicio adicional** (no incluido en las capas actuales): cargo por equipo y/o por GB protegido [a definir].
- La consola gana la pantalla «Backups» y reglas de alerta; el instalador de Windows gana un módulo opcional de Kopia.

## Resultados de B0 · servidor de repositorio (Linux, Kopia v0.23.1, disco local)
Reproducible con `deploy/backup/lab/probar-servidor.sh` (20 comprobaciones, todas en verde). **No prueba Windows ni la nube.**

| Punto del ADR | Resultado |
|---|---|
| 2 · Un equipo no puede borrar | **Con los permisos por defecto, SÍ puede**: borra sus propias copias y puede bajar su retención. Con dos cambios queda resuelto (abajo) |
| 5 · Restauración | Restaurar una copia completa es idéntico al original. Archivo suelto y montaje no se probaron |
| 6 · API para la consola | La API HTTP del servidor (`/api/v1/sources`) **no sirve** para el usuario de lectura (acceso denegado). Sí sirve **conectarse como cliente de solo lectura** y correr `kopia snapshot list --all --json`: da fecha de inicio, tamaño, archivos fallidos y retención de cada copia de todos los equipos |
| Deduplicación | El mismo archivo de 3 MB en dos equipos ocupa una sola vez en el repositorio |
| Aislamiento | Un equipo no ve las copias de otro (los datos sí son compartidos dentro del repositorio: por eso uno por cliente) |
| Mantenimiento | Un cliente no puede correrlo («solo en repositorio directo»); el servidor sí (vencimiento y mantenimiento completo) |

**Los dos cambios de permisos obligatorios** (probados):
1. Reemplazar la regla `FULL` sobre las copias propias (`type=snapshot,hostname=OWN_HOST,username=OWN_USER`) por **`APPEND`**.
   Resultado: el equipo crea copias pero «access denied» al borrar.
2. Reemplazar la regla `FULL` sobre las políticas propias (`type=policy,…`) por **`READ`**. Si no, un equipo comprometido puede bajar su retención
   a 1 copia y el mantenimiento del servidor borraría el resto.
Después de cada cambio de ACL o de usuarios: `kopia server refresh` con las credenciales de control (si no, tarda 5 a 10 minutos).

**Consecuencias de diseño que salieron del laboratorio**
- **Un usuario del servidor por equipo** (`equipo@cliente`, cada uno con su clave): no hay credencial compartida. El enrolamiento debe crear ese usuario
  al instalar, lo que exige un pequeño servicio en el servidor de backup (la consola no debería tener acceso directo al repositorio). A diseñar en B1.
- **La consola monitorea como cliente de solo lectura** (`monitor@consola`, `READ` sobre todas las copias), no por la API HTTP.
- **Las acciones** (VSS en Windows) se activan con `--enable-actions` al conectar, y las de carpeta **no se heredan**: deben fijarse por carpeta; con
  `--persist-action-script` el script puede vivir en el repositorio. Como los clientes no pueden escribir políticas, **solo el administrador** las define.
- **Sin cuotas:** un equipo comprometido puede llenar el almacenamiento agregando datos (aunque no borre). Hay que vigilar el crecimiento y alertar.
- **El binario se compiló desde el código fuente oficial** (`go install` desde el proxy de Go); en producción hay que descargar el oficial y verificar su suma de control.

## Pendiente de B0 (necesita equipos reales o la nube)
Puntos 1 (Windows 11 con VSS), 3 (Cloudflare y gRPC), 4 (rendimiento y límite de ancho de banda), 5 (equipo reinstalado por PXE y restaurado) y 7 (retención de objetos en la nube).
Guía: `docs/11-guia-laboratorio-kopia-windows.md`.

## B1 · Servicio de backup (hecho en Linux con disco local)
`deploy/backup/` implementa lo que B0 mostró que hace falta: un servicio (`backupd`) que crea **un repositorio y un servidor de Kopia por cliente**,
aplica los **permisos endurecidos** (copias propias en `APPEND`, políticas propias en `READ`), crea un **usuario por equipo** con clave propia, un usuario de **solo lectura**
para la consola, **revoca y renueva** claves, vence copias y hace el **mantenimiento diario**, y reinicia solos los servidores. Su API devuelve el **estado por equipo**
(última copia, tamaño, fallos, equipos sin copias). Verificado con Kopia real por `deploy/backup/test_backupd.py` (34 comprobaciones). Ver `deploy/backup/README.md`.
La **guarda cifrada de la clave** del repositorio en la consola queda para B3 (hoy se muestra una vez y se puede exportar).

## B2 — Agente en Windows (implementado; **sin probar en Windows**)

- **Activación** (operador, pantalla Instaladores → «Copias de seguridad»): la consola crea el repositorio del cliente en `backupd` y guarda su clave
  cifrada (Fernet, como los demás secretos): es la custodia, sin ella no se restaura. Variables: `ITIER_BACKUP_URL/TOKEN/FP`.
- **Consola → backupd**: HTTPS con **huella fijada**; la huella se compara tras el handshake y antes de mandar el token.
- **Alta de equipos**: el instalador lleva una clave de alta por cliente (`backup_key`, rotable) y pide `POST /backup/{clave}/enrolar`. El equipo recibe
  credenciales propias (`equipo@cliente`). La clave pública **solo crea equipos nuevos** (409 si existe): renovar lo hace el operador; límite por IP, por
  cliente y `ITIER_BACKUP_MAX_EQUIPOS` (500).
- **Instalador** (`windows.ps1.tmpl`, `Instalar-Backup`, `-SinBackup`): baja Kopia desde `ITIER_KOPIA_WIN_URL` y **verifica el SHA256**
  (`ITIER_KOPIA_WIN_SHA256`; sin él el módulo no se incluye), conecta con la clave por variable de entorno, protege la carpeta con icacls, y registra la tarea
  `iTier-Backup` (SYSTEM, diaria 01:00 + hasta 2 h aleatorias, `StartWhenAvailable`).
- **Copia**: `backup.ps1` crea una instantánea VSS, la monta en `C:\ProgramData\iTier\vss\C` (ruta constante) y copia `…\Users`; si VSS falla, copia `C:\Users`
  directo y lo anota. **No se usan acciones de Kopia** (un servidor con acciones sería un canal de ejecución remota hacia todos los equipos).
- **Pendiente**: ejecutar `docs/11` en Windows real (VSS, ACL, tarea programada, tamaño de la primera copia) y B3 (pantalla de estado y alertas).

## B3 — Pantalla de estado, alertas y custodia (implementado; probado en modo demo)

- **Pantalla** `/clientes/{slug}/backup` (permiso `instaladores`): por equipo, estado (al día / con fallos / atrasado >48 h / nunca copió / recién agregado), última copia, tamaño, y acciones: revocar equipo, correr mantenimiento, ver la clave del repositorio.
- **Alertas**: un vigía (cada hora, no corre en demo) lee `estado` de cada cliente con backup. Un equipo atrasado o que nunca copió (pasadas 48 h del alta) abre **una** alerta (`backup_alertas`) con ticket en GLPI (prioridad media) y push; cuando vuelve a copiar, se cierra y se deja un seguimiento en el ticket. `backupd` ahora devuelve `altas` (fecha de alta por equipo) para distinguir «nuevo» de «nunca copió».
- **Custodia de la clave**: se muestra solo por POST con CSRF, sin caché, y cada vista queda en la auditoría (`backup.clave_repositorio.vista`). Guardarla fuera de la consola es obligatorio: si se pierde `ITIER_CONSOLE_SECRET` no se puede descifrar.
- **Pendiente**: informe mensual por cliente (PDF/correo), renovación de credenciales de un equipo desde la pantalla, restauración guiada (B4).

## B4 — Reinstalar y restaurar (implementado; **sin probar en Windows**)

- **Reinstalación autorizada**: un equipo ya dado de alta no puede volver a pedir credenciales (409). El operador pulsa «Reinstalar» en la pantalla de backup: el equipo puede renovar **una vez durante 24 h** (tabla `backup_reinstalar`, auditado). Las credenciales viejas dejan de servir. Sigue sin haber renovación con solo la clave pública.
- **Restauración**: el instalador deja `restaurar.ps1` junto a Kopia; trae la última copia (o un perfil) a `C:\Restauracion-iTier` sin pisar nada. El equipo puede leer sus propias copias (ACL `APPEND` incluye lectura).
- Procedimiento completo y casos especiales (otro nombre, equipo robado, consola perdida): `docs/12-reinstalar-y-restaurar.md`.

## B5 — Modo S3: cada equipo directo al bucket del cliente (implementado; probado contra un S3 de prueba, **no contra un proveedor real ni en Windows**)

**Por qué:** probado en W3, el túnel de Cloudflare corta cualquier sesión de Kopia de más de ~115 s (`RST_STREAM INTERNAL_ERROR`), y además los datos pasan por el VPS. Con este modo los equipos escriben directo en el bucket.

- **Por cliente se elige el modo**: «servidor» (backupd, el de siempre) o «S3». En la pantalla de backup de la consola se carga endpoint, bucket, región y credenciales; **se prueba** (listar, escribir, leer, borrar un objeto) y recién ahí se guarda (secreto cifrado). Cliente SigV4 propio (`adapters/s3.py`), verificado contra botocore.
- **Un repositorio Kopia por equipo** (`<cliente>/<equipo>/`) con **su propia clave** (se genera al dar de alta, la consola la guarda cifrada: custodia, «Ver clave» por equipo, auditado). No se deduplica entre equipos. La clave de un equipo no abre el repositorio de otro (probado con Kopia real).
- **Alta**: igual que antes (clave pública por cliente, solo crea equipos nuevos, 409 si existe). La **reinstalación autorizada devuelve la misma clave** (es el mismo repositorio) y un token de informe nuevo.
- **Instalador**: `repository connect s3`, si no existe `create`; política de retención/compresión/exclusiones **local** (el equipo es dueño de su repositorio); `backup.ps1` informa el resultado a la consola (`POST /backup/{clave}/reporte`, con token propio por equipo). La consola no abre los repositorios.
- **Alertas** (equipo atrasado o sin copias → ticket + push) funcionan igual, sobre lo que informan los equipos.
- **Riesgo conocido**: con proveedor «genérico» las credenciales S3 son **las mismas para todo el cliente**; un equipo comprometido puede borrar las copias de los demás. Mitigar con versionado o bloqueo de objetos y una credencial acotada al bucket. **Pendiente**: credenciales por equipo limitadas a su prefijo (R2/B2/AWS por API; falta elegir proveedor) y revocación real de un equipo (hoy «Revocar» solo le quita el informe).
- **Pendiente**: probar con un bucket real (permisos mínimos, bloqueo de objetos), el instalador en Windows, y que el equipo mantenga la retención sin que el servidor la fuerce.
- Pruebas: `MOTO_SERVER=/ruta/moto_server KOPIA=/ruta/kopia python consola/tests/smoke_demo.py` (21 comprobaciones del modo S3, con Kopia real contra un S3 simulado).

## B6 — Cloudflare R2 con credenciales temporales por equipo (implementado; **sin probar contra R2 real**: la cuenta todavía no tiene R2 habilitado)

- **Por qué R2 así:** los tokens de R2 se acotan al bucket, no a una carpeta. Para que cada equipo solo toque lo suyo se usan **credenciales temporales** (`prefixPaths`), documentadas en «R2 · Temporary credentials».
- **Cómo:** el cliente carga en el panel el ID de cuenta, el bucket y la Access Key ID + Secret de un token de R2 con *Object Read & Write* limitado a ese bucket. La consola **firma localmente** un JWT HS256 por equipo (`adapters/r2.py`; secret = SHA-256 del JWT; session token = base64(`jwt/…`)), sin guardar ningún token de la cuenta de Cloudflare ni llamar a su API. Vencen a las **12 h**. Verificado contra la documentación y con PyJWT (firma, audiencia, carpeta, vencimiento).
- **Renovación:** el equipo pide credenciales frescas antes de cada copia (`POST /backup/{clave}/credenciales`, con su token) y reconecta Kopia con `--session-token`. Revocar a un equipo = dejar de renovarle: pierde el acceso como mucho en 12 h. Revocar el token padre corta a todos al instante.
- **Prueba al guardar:** además de la del bucket, se mintea una credencial temporal de un equipo ficticio y se comprueba que sirve en su carpeta y que **escribir fuera de ella es rechazado**. Es la comprobación que va a confirmar el aislamiento en R2 real.
- **Pendiente:** habilitar R2, probar todo contra R2 real (TTL máximo admitido, `ListObjectsV2` limitado por prefijo, multipart de Kopia), bucket locks de R2 contra borrado, y el instalador en Windows.
