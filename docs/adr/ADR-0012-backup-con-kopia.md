# ADR-0012 — Backup de equipos con Kopia (servidor de repositorio, agente por equipo)

- Estado: **propuesta** · pendiente de validar en laboratorio (etapa B0). Nada de lo que sigue está implementado ni probado todavía.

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
   pueden **agregar** (ACL `APPEND`). Un ransomware en un equipo no puede borrar los backups.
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
