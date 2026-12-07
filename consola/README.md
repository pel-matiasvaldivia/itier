# Consola de iTiers (plano de control)

La web desde donde se **opera toda la plataforma** sin entrar a los dashboards de
GLPI ni de Zabbix. Es un **backend-for-frontend (BFF)**: no reemplaza a esos
sistemas, los orquesta por sus APIs. Corresponde al *plano de control* que el
roadmap (`docs/06`) menciona en todas las fases. Diseño en
[`docs/adr/ADR-0008`](../docs/adr/ADR-0008-plano-de-control-consola.md).

> Andamiaje de referencia, no producto llave en mano. Repasá los puntos ⚠ (sobre
> todo la API de GLPI 11) antes de exponer nada.

## Qué hace (v1)

- **Login con 2FA.** Usuarios propios (contraseña Argon2id) + segundo factor TOTP
  obligatorio (Google/Microsoft Authenticator, Aegis). Bloqueo por intentos,
  cookies firmadas httponly+secure+samesite, tokens CSRF en cada formulario.
- **Tablero.** Salud de GLPI y Zabbix y resumen de la flota de clientes.
- **Alta de cliente** (el flujo central). En un paso crea: la **entidad en GLPI**,
  el **grupo de hosts** y el **proxy con PSK** en Zabbix, y genera el **bundle de
  enrolamiento** (fragmento de `.env` + PSK) que se pega en `deploy/cliente/` del
  appliance. Los nombres calzan con `deploy/cliente/docker-compose.yml`.
- **Instaladores preconfigurados** (enrolamiento automatizado). Por cliente, la
  consola entrega todo listo, sin cargar nada a mano:
  - **Appliance:** comando de una línea (`curl …/enrolar/<token>/install.sh | sudo bash`)
    que instala Docker, escribe compose + `.env` + PSK, deja `itier.service` y
    reporta a la consola. El túnel a Zabbix (Cloudflare Tunnel + Access, ADR-0010)
    es **común a todos los clientes**: se configura una vez en la consola.
  - **Equipos Windows:** enlace de descarga que se **envía por correo** al cliente
    (SMTP opcional) → instalador `.cmd` de doble clic que se autoeleva (UAC) e
    instala GLPI Agent + Zabbix Agent 2 en silencio; y `.ps1` para GPO/RMM.
  - **Autoasignación:** el alta crea la regla de GLPI (tag → entidad) y el
    autorregistro de Zabbix (metadata → grupo), así los equipos aparecen solos.
  - **Control post-instalación:** cada instalador verifica al terminar que los
    servicios estén corriendo y que haya conexión, le muestra el resultado a quien
    lo ejecutó y lo **reporta a la consola**. En Instaladores → *Equipos instalados*
    se ve, por equipo, si la instalación fue correcta y si ya está **transmitiendo**
    (confirmado del lado del servidor: aparece en GLPI / envía datos a Zabbix).
  Los enlaces vencen, tienen usos acotados, son revocables y quedan auditados.
  Requiere `ITIER_CONSOLE_PUBLIC_URL`.
- **Agentes de Zabbix.** Estado del proxy del cliente y de sus hosts; **vincular**
  un host al proxy y grupo del cliente.
- **Descubrimiento de red (SNMP).** Por cliente, cargás los **rangos de IP** a
  barrer y una **credencial SNMP** (v1/v2c o v3); la consola los crea en GLPI
  (SNMPCredential del core + IPRange del plugin GlpiInventory, en la entidad del
  cliente) y el `glpi-agent` del appliance toma el trabajo. Sin entrar a GLPI.
- **Criticidad (curación de CMDB).** Por cliente, clasificás la **criticidad** de
  cada CI (crítica/alta/media/baja). Se guarda en GLPI (*business criticity*) y es
  la **fuente que lee el agente de borde** para fijar su techo de autonomía
  (crítica→L2, alta→L3). Ver [`docs/07` §6.2](../docs/07-manual-operativo.md).
- **Tickets de GLPI.** Listar, ver, crear y asignar. El Tablero muestra los
  recientes con técnico asignado.
- **Portal del cliente** (`/portal`). Superficie **separada y acotada por tenant**:
  un usuario de portal ve **solo su empresa** (sus tickets y equipos), nunca las
  rutas del operador ni datos de otros clientes. El operador crea los accesos
  desde el detalle del cliente. Ver [`docs/08`](../docs/08-modelo-operativo-y-negocio.md).
- **Auditoría.** Bitácora append-only encadenada por hash (toda acción que cambia
  estado queda sellada; una edición del pasado rompe la cadena — OWASP ASI10).

## Stack

FastAPI + Jinja2, renderizado en el servidor. Todo en Python (igual que el agente
de borde), un solo contenedor, sin build de Node. Estado en SQLite. Dependencias
mínimas y auditables: ver `pyproject.toml`.

## Probar ya, en modo demo (sin GLPI/Zabbix)

```sh
cd consola
python -m venv .venv && . .venv/bin/activate
pip install -e .

export ITIER_CONSOLE_DEMO=1
export ITIER_CONSOLE_COOKIE_SECURE=0      # para http://localhost
export ITIER_CONSOLE_DB=./consola.sqlite3
itier-console                              # http://127.0.0.1:8080
```

En demo se crea `admin` / `itier-demo-admin`. Al primer login vas a **enrolar el
2FA** (escaneás el QR y ponés el código). Los datos de GLPI/Zabbix son de ejemplo.

## Desplegar en producción (detrás de NPM)

> **Camino recomendado: integrada al stack del VPS.** La consola ya está cableada
> como el servicio `consola` en [`deploy/vps/`](../deploy/vps/): habla con GLPI y
> Zabbix por la red interna (`http://glpi`, `http://zabbix-web:8080`), sin exponer
> sus APIs. Seguí [`deploy/vps/README.md` → "Consola de operación"](../deploy/vps/README.md)
> (incluye cómo generar los tokens de API). Lo de abajo es para correrla
> **sola**, en un host aparte o en desarrollo.

NPM corre en **otro VPS de la LAN** (misma topología que el resto): la consola
publica su puerto y NPM lo alcanza por `IP-LAN:puerto`.

```sh
cd consola
cp .env.example .env
# Completá .env. Imprescindibles:
#   ITIER_CONSOLE_SECRET  → openssl rand -hex 32
#   ITIER_CONSOLE_ADMIN_PASSWORD
#   ITIER_GLPI_URL / ITIER_GLPI_APP_TOKEN / ITIER_GLPI_USER_TOKEN
#   ITIER_ZBX_URL / ITIER_ZBX_TOKEN  (o ITIER_ZBX_USER + ITIER_ZBX_PASSWORD)
#   ITIER_ZBX_SERVER_HOST, ITIER_PUBLIC_GLPI_URL  (para el bundle)
nano .env

docker compose up -d --build
```

En NPM (en el otro VPS): *Proxy Host* → `http://<IP-LAN-de-este-host>:8083`
(o el `CONSOLE_PORT` que fijes), con dominio y certificado. Pestaña **SSL**:
*Force SSL* + *HTTP/2*. **Firewall:** limitá ese puerto a la IP del VPS de NPM.

### Cómo llega la consola a GLPI y Zabbix

- **Opción A — puertos publicados (por defecto).** La consola los alcanza por el
  host: `ITIER_GLPI_URL=http://host.docker.internal:8884`,
  `ITIER_ZBX_URL=http://host.docker.internal:8885` (el compose ya mapea
  `host.docker.internal`).
- **Opción B — red interna del stack.** Descomentá el bloque `networks` del
  `docker-compose.yml` para unir la consola a `itier-vps_interna` y usá los
  nombres de servicio: `ITIER_GLPI_URL=http://glpi`,
  `ITIER_ZBX_URL=http://zabbix-web:8080`. Más limpio si está en el mismo VPS.

## Administrar operadores (CLI)

```sh
# En el contenedor:  docker compose exec consola itier-console-admin <cmd>
itier-console-admin add --user ana --admin     # operador; pide la clave; enrola 2FA al entrar
itier-console-admin add-cliente --user contacto@acme --client acme   # usuario de PORTAL
itier-console-admin passwd --user ana          # restablecer contraseña
itier-console-admin reset-2fa --user ana       # si perdió el segundo factor
itier-console-admin disable --user ana
itier-console-admin list
```

Los usuarios de **portal** también se crean desde la UI: en el detalle del
cliente, sección **"Usuarios del portal"**. Entran por `/portal` (ven solo su
empresa) y, como cualquier usuario, cambian la clave y enrolan 2FA al primer
ingreso.

## Seguridad

- **Secretos en reposo.** El SQLite (`/data`) guarda hashes de contraseña, secretos
  TOTP y **las PSK de los proxies**. Protegé el volumen (dueño del proceso, sin
  lectura de terceros) y respaldalo cifrado.
- **2FA obligatorio.** Ningún usuario opera sin enrolar su segundo factor.
- **Auditoría.** Revisá `/auditoria`; la cadena de hash se verifica en cada carga.
- **Hardening del contenedor.** `no-new-privileges`, FS de solo lectura + tmpfs,
  usuario no-root. Mantené la consola **solo** detrás de NPM, nunca expuesta
  directo a internet.

## ⚠ A verificar antes de producción

- **API de GLPI 11.** `adapters/glpi.py` usa el API REST clásico (`apirest.php`,
  App-Token + user_token). GLPI 11 es reciente: confirmá ruta, autenticación y
  campos de `Entity`/`Ticket`. Todo el acoplamiento está en ese archivo.
- **API de Zabbix 7.0.** `adapters/zabbix.py` usa `proxy.create` con `name` +
  `operating_mode` y PSK, y `host.get` con disponibilidad a nivel de interfaz.
  Confirmá contra tu versión exacta.
- **Autoasignación.** La regla `RuleImportEntity` de GLPI y la acción de
  autorregistro de Zabbix se crean por API con formas no verificadas contra los
  servers reales; si fallan, el alta sigue y el detalle queda en Instaladores.
- **Instalador de Windows.** `windows.cmd.tmpl`/`windows.ps1.tmpl` no se pudieron probar en un Windows real:
  verificá las propiedades MSI (GLPI Agent: `SERVER/TAG/EXECMODE/RUNNOW`; Zabbix
  Agent 2: `SERVER/SERVERACTIVE/HOSTNAME/HOSTMETADATA`) y que la URL del MSI de
  Zabbix (`ITIER_ZBX_AGENT_MSI_URL`) exista. La asignación a la entidad por tag y
  el autoregistro por metadata se configuran en GLPI/Zabbix.
- **Rollback del alta.** Si un paso externo falla, el cliente queda con
  `estado=error` y lo ya creado, para reintentar/limpiar a mano. No hay
  compensación automática entre sistemas (es deliberado en v1).

## Estructura

```
consola/
├── itier_console/
│   ├── main.py            app factory, middleware, seed de admin
│   ├── config.py          configuración desde entorno
│   ├── db.py              esquema SQLite (usuarios, clientes, auditoría)
│   ├── security.py        Argon2id, TOTP, CSRF, lockout
│   ├── auth.py            rutas login / 2FA / enrolamiento / logout
│   ├── audit.py           bitácora encadenada por hash
│   ├── cli.py             administración de operadores
│   ├── adapters/          glpi.py, zabbix.py (API + modo demo)
│   ├── services/          onboarding, enrolamiento, agents, tickets
│   ├── routes/            dashboard, clients, agents, tickets, audit
│   ├── deploy_templates/  compose del cliente + plantillas de instaladores
│   ├── templates/         Jinja2 (tema claro)
│   └── static/            app.css, app.js
├── Dockerfile  ·  docker-compose.yml  ·  .env.example  ·  pyproject.toml
```


## Activos de un cliente

Ficha del cliente → **Activos**: lista de notebooks, desktops, monitores, celulares (y «otro») con etiqueta, marca, modelo, serie, IMEI/línea, compra y garantía, y su
**asignación a personas** del cliente (las mismas que figuran como contactos; no hace falta que tengan correo o WhatsApp). Cada movimiento (alta, asignación, devolución,
estado) queda en el historial del activo y en la auditoría. Estados: en uso, en stock, en reparación, de baja. Se puede **importar desde Excel/CSV**, exportar, y el cliente ve su lista
(solo lectura) en el portal → **Mis activos**. Un activo solo se asigna a personas del mismo cliente. Es un registro propio de la consola, independiente del inventario automático de GLPI.

### Personas desde Microsoft 365 / Google Workspace

En Activos → Personas, «Sincronizar usuarios» trae como personas a los usuarios **con licencia activa** de las nubes conectadas al cliente: en Microsoft 365, cuentas habilitadas con al
menos una licencia asignada (quedan afuera buzones compartidos, salas, invitados y bloqueados); en Google Workspace, cuentas no suspendidas ni archivadas (el directorio de Google no informa la licencia).
Se completan cargo y área, no se duplican las ya cargadas (por correo) y se desactivan las que dejaron de cumplir —si tienen activos asignados no se desactivan y se avisa—. Las personas traídas
con correo quedan también como contactos del cliente (sus correos a soporte abren tickets de ese cliente). Un correo ya cargado en otro cliente no se trae.

### Activos ↔ agente de GLPI

El **GLPI Agent** corre en Windows, macOS y Linux: reporta notebooks y desktops (y servidores). **No existe agente de GLPI para iOS ni para Android actual**, así que los celulares y los
monitores se llevan a mano en la lista (para celulares la vía habitual es un MDM). En Activos, «Sincronizar con GLPI» cruza los activos con las computadoras del cliente en GLPI (por número
de serie o, si no hay, por nombre = etiqueta), vincula las que coinciden y agrega a la lista las que faltan. Cada activo vinculado muestra si el agente está **reportando** (inventario ≤ 3 días),
**atrasado** (≤ 14) o **sin reportar**, y hay un filtro de notebooks/desktops **sin agente** para detectar equipos sin gestionar. El vínculo se puede hacer o quitar a mano en el detalle.

## Respuestas y avisos al cliente

El cliente ve en el portal la conversación de su ticket (sin las notas internas) y puede responder desde ahí; si el ticket estaba resuelto, lo reabre.
Cuando soporte responde o resuelve, se avisa al cliente: a quien pidió el soporte por su canal (WhatsApp, correo, o el correo del usuario del portal que
abrió el ticket); si no hay origen, a los usuarios del portal y contactos del cliente que tengan correo. Cuando el cliente responde, se avisa a la casilla de
soporte (`ITIER_SOPORTE_EMAIL`). Los correos salen por el SMTP de la consola (`ITIER_SMTP_*`) e incluyen el enlace al portal (`ITIER_CONSOLE_PUBLIC_URL`).

## Clave única del operador

Cuando un operador cambia su clave en la consola (el cambio forzado del primer ingreso o uno voluntario), la consola la lleva a su cuenta de GLPI y de
Zabbix, y recrea la de MeshCentral (su API no permite fijar la clave de otro usuario). Si un sistema falla se avisa cuál. Cambiarla directamente en
GLPI, Zabbix o Mesh no se refleja en los demás.

## Canales de entrada (correo y WhatsApp)

Los pedidos de soporte por correo (buzón IMAP) y WhatsApp (webhook de OpenWA, `/hooks/whatsapp/<token>`) pasan por
`services/canales.py`: se identifica al cliente por persona o por dominio registrado, se abre el ticket en su entidad de GLPI
(o se suma como seguimiento) y lo no reconocido queda en la **Bandeja** (`/bandeja`, PM/administrador). Alta y operación:
`deploy/vps/README.md` → «Canales de entrada». La cuenta IMAP y el QR de WhatsApp se configuran en la pantalla **Canales** (administrador); los ajustes se guardan en la base (`ajustes`, secretos cifrados). WhatsApp vía OpenWA es una API no oficial: ver la advertencia allí.

## Microsoft 365 por cliente

Ficha del cliente → **Microsoft 365**: conecta el tenant (consentimiento de administrador sobre una app multi-tenant del MSP) y
permite el ABM de sus usuarios por Microsoft Graph (`adapters/m365.py`, `routes/m365.py`). La app (client id y secreto) se carga en
`/m365/aplicacion` (administrador, secreto cifrado). Alta y permisos: `deploy/vps/README.md` → «Microsoft 365».

## Google Workspace por cliente

Ficha del cliente → **Google Workspace**: conecta el dominio (delegación en todo el dominio con una cuenta de servicio del MSP) y permite el
ABM de sus usuarios (`adapters/gws.py`, `routes/gws.py`). La cuenta de servicio se carga en `/gws/aplicacion` (administrador, cifrada). No se opera
sobre administradores del dominio. Alta y permisos: `deploy/vps/README.md` → «Google Workspace».

## Horas y rentabilidad por cliente

Los técnicos registran el tiempo en cada ticket («Tiempo dedicado», va a las tareas de GLPI). La pantalla **Horas**
(administrador) suma por cliente y por persona, aplica la tarifa por hora de cada uno y la parte del costo de la plataforma,
y compara contra lo facturado (pesos → USD con la cotización del BCRA, que se trae con un botón o se carga a mano).

## Soporte remoto (MeshCentral)

En el panel Equipos, «Conectar» abre el equipo con tres pestañas embebidas: **Escritorio**, **Terminal** y **Archivos** (viewmode 11/12/13 de MeshCentral). Cada vista se abre con su propio enlace y queda en la auditoría.

`ITIER_MESH_URL`, `ITIER_MESH_USER`, `ITIER_MESH_PASSWORD` (cuenta de servicio **sin 2FA**). Al dar de alta o reprovisionar un
cliente se crea su grupo `itier-<slug>` y el instalador de Windows instala el Mesh Agent de ese grupo (ADR-0011).
Alta del servidor: `deploy/vps/README.md` → «Soporte remoto: MeshCentral».


## Ícono «Solicitar ayuda» en los equipos

El instalador de Windows (`.cmd`/`.ps1`) deja un ícono junto al reloj (tarea programada **iTier-Ayuda**, al iniciar sesión cualquier usuario). Al tocarlo se abre el formulario de iTiers con el **equipo** (`%COMPUTERNAME%`) y el **usuario de Windows** ya cargados, y esos datos quedan escritos en el ticket.

- **B · Sin usuario (empleados):** `https://<consola>/ayuda/<clave>`. La clave es **por cliente**, la lleva el instalador y se **rota** desde *Clientes → Instaladores* (el enlace viejo deja de funcionar y hay que volver a descargar el instalador). Solo permite **abrir un ticket** en la entidad de ese cliente: no lee nada. Defensas: CSRF, campo trampa anti-bots, límite de pedidos (6 cada 10 min por IP, 60 por hora por cliente) y urgencia máxima «alta». Con correo, las respuestas de soporte le llegan; sin correo, soporte lo contacta.
- **A · Con usuario del portal (administradores):** menú «Mis pedidos» → `/portal/tickets`; `…/portal/tickets/nuevo?equipo=…&usuario=…` precarga el formulario. Si no hay sesión, el login **vuelve** al formulario (solo se aceptan rutas `/portal…`).
- El equipo y el usuario que manda el enlace son una **pista** (se limpian y se anotan): la entidad sale siempre de la sesión (A) o de la clave (B).
- Sin ícono: `-SinAyuda` en el `.ps1`. Para quitarlo de un equipo: `Unregister-ScheduledTask iTier-Ayuda -Confirm:$false` y borrar `%ProgramFiles%\iTier\iTier-Ayuda.*`.
- ⚠ El script de bandeja (PowerShell + NotifyIcon) **no se probó en un Windows real**: probalo en 2–3 equipos antes del despliegue masivo. Más adelante puede reemplazarse por un `.exe` firmado.

### Windows bloquea el agente de Mesh («Control de aplicaciones»)

Si el instalador termina con «Una directiva de Control de aplicaciones bloqueó este archivo», el GLPI Agent quedó bien pero **Windows no dejó ejecutar `meshagent.exe`**: el agente que entrega MeshCentral está firmado con el certificado **autofirmado del propio servidor**, que ninguna política de seguridad reconoce. Pasa con **Smart App Control** (Windows 11 de fábrica) o con una política **WDAC/AppLocker** de la empresa. El instalador ahora sigue con el resto (Zabbix, ícono de ayuda) y lo informa al final.

- **Equipo de prueba:** *Seguridad de Windows → Control de aplicaciones y navegador → Smart App Control* → *Desactivado* (no se puede volver a activar sin reinstalar Windows). Con WDAC/AppLocker, permitir `meshagent.exe` por hash o editor.
- **Solución real:** firmar el agente con un certificado de firma de código reconocido (el mismo que firmaría el instalador). MeshCentral lo permite: ver su documentación de *code signing* (`settings.externalsignjob` ejecuta un script de firma sobre cada agente generado). Con eso desaparece el bloqueo en equipos con Smart App Control y ya no hay que tocar políticas.

## Despliegue desatendido de Windows (Ventoy)

*Clientes → Instaladores → «Despliegue de Windows (Ventoy)»* (`/clientes/<cliente>/despliegue`) arma, por cliente, el paquete para un pendrive con **Ventoy**: instalación de Windows 11 sin intervención con los agentes de iTiers ya puestos.

- **Qué descarga:** un ZIP con `ventoy/ventoy.json` (enlaza la ISO con la plantilla), `ventoy/script/itier-<cliente>-win11.xml` (autounattend) y un `LEEME.txt`. La **ISO oficial** la trae el técnico (la licencia es del cliente) y se copia a `ISO/` con el nombre indicado.
- **Qué hace la plantilla:** idioma y región de Argentina, UEFI/GPT (EFI 260 MB + MSR + C:), **borra el disco 0**, crea un administrador local con clave temporal (se obliga a cambiarla), sin pantallas de cuenta Microsoft, nombre `PREFIJO-serie` opcional, saltea requisitos de Windows 11 solo si se pide, y al primer inicio de sesión baja e instala los agentes de iTiers (inventario + soporte remoto + ícono de ayuda) y reinicia.
- **Agentes:** se bajan de `/descargar/<token>/instalador.ps1`, un enlace de tipo «equipos» que **vence** (1–60 días) y tiene **tope de usos** (1–1000 equipos). Cada equipo instalado consume un uso.
- **Seguridad:** la clave temporal va en **texto claro** dentro del XML (lo exige Windows) y **no se guarda ni se audita**; el LEEME avisa que se guarde el pendrive y se borre el archivo al terminar. Auditoría: `despliegue.paquete.generado` con las opciones (sin la clave).
- **Por la red (PXE):** el mismo formulario ofrece «Por la red»: genera la plantilla desatendida para **iVentoy** (servidor PXE de Ventoy) más una guía. Hace falta un equipo o VM **encendido en la red del cliente**, mismo segmento, con IP fija, donde se copian las ISO. Si el DHCP del cliente no se puede tocar, iVentoy se usa en modo Proxy/ProxyNet. ⚠ La edición gratuita de iVentoy **no permite uso comercial**: un proveedor de TI necesita la Pro (confirmar condiciones en iventoy.com). La alternativa libre (dnsmasq + iPXE + WinPE) existe pero hay que armarla y mantenerla.
- **Reinstalar un equipo en uso, sin pendrive y sin AMT:** la misma pantalla ofrece `reinstalar-por-red.ps1`, que fija el **próximo arranque por red (PXE) una sola vez** con `bcdedit /set {fwbootmgr} bootsequence` y reinicia. Solo UEFI con el arranque por red habilitado en la BIOS. Salvaguardas: `-SoloVerificar` (no cambia nada), `-Confirmo` y `-Motivo` obligatorios, cuenta regresiva cancelable con `shutdown /a`, registro en `%ProgramData%\iTier\reinstalar.log`. Se lanza desde MeshCentral («Ejecutar comandos» o terminal). ⚠ Puede fallar si el firmware no publica una entrada de red en NVRAM, y el servidor iVentoy debe tener una selección automática (ISO + plantilla) por defecto o el equipo queda esperando en el menú. No se probó en equipos reales; un botón en la consola que lo lance por Mesh queda para después de validarlo en laboratorio.
- **Guía de laboratorio con una VM:** `docs/09-guia-laboratorio-despliegue.md` (pruebas A, B y C, matriz de resultados y criterios para llevarlo a un cliente).
- ⚠ **No se probó en equipos reales:** probalo en una máquina virtual antes de usarlo. Cosas a validar: que Ventoy ofrezca «Boot with auto installation template», que el nombre de la edición coincida con la imagen de tu ISO, que pida o no la clave de producto, y que `VTOY_WIN11_BYPASS_CHECK` lo respete tu versión de Ventoy. Con **Smart App Control** activo, el agente de Mesh se bloquea hasta firmarlo (ver *Agente de Mesh firmado* en `deploy/vps/README.md`).

## Rendimiento y diagnóstico de lentitud

Cada pantalla consulta GLPI, Zabbix y MeshCentral. Para que no se sienta lenta:
- **Sesión y lecturas reutilizadas** (`ITIER_ADAPTER_CACHE_S`, 60 s por defecto): una sola sesión de GLPI y un solo token de Zabbix para
  todas las pantallas; la lista de equipos y los discos/antivirus se bajan una vez para todos los clientes. «Actualizar datos» en Equipos las salta.
- **Consultas en paralelo** en Tablero y Equipos (tardan lo de la más lenta, no la suma).
- **Estáticos con huella** (`app.css?v=…`): el navegador los guarda un año, sin revalidar en cada pantalla.
- **Barra de progreso** al navegar, para que el clic tenga respuesta inmediata.

Para saber **dónde se pierde el tiempo**: DevTools → Network → la petición de la pantalla → *Timing* → `Server-Timing`
(`app` = total del servidor; `glpi`, `zabbix`, `mesh` = lo que tardó cada uno y cuántas llamadas). Si `app` es bajo y la petición tarda mucho,
la demora es de red (Cloudflare/túnel). Las pantallas que superan 1 s quedan en el log como `LENTO … (glpi=…ms/n zabbix=…)`.


## App móvil (PWA) y avisos de guardia

La consola es una **app instalable** (PWA): sin tiendas, ~sin peso extra, en iPhone y Android.

- **Instalar:** Android (Chrome) → ⋮ → «Instalar app». iPhone (Safari, iOS 16.4+) → Compartir → «Agregar a pantalla de inicio».
- **Guardia** (`/guardia`, pantalla de inicio de la app): alertas de red activas y tickets abiertos con **Responder** y **Tomar** de un toque; en el celular el menú es una barra inferior.
- **Avisos push:** desde Guardia, «Activar avisos en este teléfono». Llegan aunque la app esté cerrada ante una caída/recuperación de red o un ticket nuevo
  (portal, correo o WhatsApp). Usa Web Push con claves **VAPID** que el servidor genera solas (la privada se guarda cifrada en los ajustes); el aviso viaja
  cifrado de punta a punta por el servicio push del navegador (Apple/Google/Mozilla). Requiere HTTPS (ya lo da Cloudflare).
- Sin señal, la app muestra una pantalla propia y se reconecta sola. Los datos siempre se piden en vivo (no se guardan en el teléfono).
- Dependencia nueva: `pywebpush` (en `pyproject.toml`).
