# 11 · Guía de laboratorio B0 (parte 2): Kopia en Windows, red y nube

Completa lo que **no** se pudo probar en Linux (ver «Resultados de B0» en `adr/ADR-0012-backup-con-kopia.md`). Antes, corré en el servidor de laboratorio
`deploy/backup/lab/probar-servidor.sh` (Linux) para confirmar que el servidor se comporta igual. Anotá cada resultado en la matriz del final.

> Todo lo de acá es **a verificar**: los comandos de Kopia salen de su documentación y del laboratorio en Linux; los de Windows y de Cloudflare no se probaron.

## 0. Qué necesitás
- Una **VM Windows 11** (la misma de `09-guia-laboratorio-despliegue.md` sirve) con unos GB de datos de prueba (documentos, un `.pst` abierto, fotos).
- El **servidor de laboratorio** con Kopia (Linux, el VPS de pruebas o una VM) y `kopia.exe` de Windows **descargado del sitio oficial, con su suma de control verificada**.
- Opcional: un bucket S3-compatible (Backblaze B2, por ejemplo) para la prueba 5, con una cuenta de prueba.

## 1. Servidor de laboratorio
Seguí `probar-servidor.sh` como guía: repositorio **por cliente**, usuarios por equipo, ACL endurecida (`APPEND` en copias propias, `READ` en políticas propias), usuario `monitor@consola`.
Para que la VM llegue al servidor, escuchá en una IP que la VM vea (`--address=0.0.0.0:51515`) y abrí el puerto en el firewall.
Tené a mano la **huella del certificado** (`SERVER CERT SHA256`).

## 2. Prueba W1 · Cliente en Windows 11 (puntos 1 y 5 del ADR)
En PowerShell **como administrador** (usá siempre el mismo `--config-file`, en una ruta que no dependa del usuario):
```powershell
$k = "C:\ProgramData\iTier\kopia\kopia.exe"; $cfg = "C:\ProgramData\iTier\kopia\repository.config"
& $k --config-file $cfg repository connect server --url https://<servidor>:51515 `
  --server-cert-fingerprint <huella> --override-username <equipo> --override-hostname <cliente> --password <clave-del-equipo> --enable-actions
& $k --config-file $cfg snapshot create C:\Users\<usuario>\Documents
& $k --config-file $cfg snapshot list
```
- **VSS:** probá con y sin el script de sombra de volumen del ejemplo de la documentación de Kopia (acciones previa y posterior de carpeta). Dejá un `.pst` de Outlook abierto o un archivo con
  bloqueo exclusivo y compará: sin VSS debería fallar ese archivo; con VSS, no. Las acciones de carpeta **no se heredan**: se definen por carpeta, **desde el servidor** (los equipos no pueden escribir políticas).
- Anotá: tiempo y tamaño de la primera copia y de una incremental; si corre como `SYSTEM`; si deja sombras de volumen sin limpiar.
- **Tarea programada:** una tarea diaria como `SYSTEM` con `snapshot create` usando el **mismo** `--config-file`. Verificá que corre sin sesión iniciada.
- **Restaurar:** un archivo suelto y una carpeta (`snapshot restore`), y compará el contenido.
- **Reinstalar y restaurar (B4):** reinstalá la VM con la plantilla de despliegue (`09`), conectala con otro usuario del equipo y restaurá los datos; cronometrá.

## 3. Prueba W2 · Un equipo comprometido (punto 2)
Desde la VM, con las credenciales del equipo: intentá `snapshot delete`, `policy set --keep-latest=1`, y `maintenance run --full`. Esperado: **todo denegado** (como en Linux).
Probá también leer `repository.config`: allí **no** debe haber credenciales del almacenamiento, solo la URL, la huella y el usuario del equipo.

## 4. Prueba W3 · Conectividad (punto 3)
El servidor de Kopia habla **gRPC sobre TLS**. Probá, en este orden y anotando cuál funciona:
1. **LAN directa** (equipo y servidor en la misma red): línea base.
2. **Por internet con DNS sin proxy y puerto abierto** (por ejemplo `backup.itiers.io` en gris hacia la IP del servidor, TCP 51515 con firewall acotado). Es lo seguro de conseguir.
3. **Por Cloudflare Tunnel:** publicar el servicio como HTTPS hacia el origen con HTTP/2 habilitado (gRPC). **No sé si funciona con el cliente de Kopia**: es la prueba. Si falla, queda la opción 2 o un servidor de repositorio dentro de la LAN del cliente.
Para cada una: ¿conecta?, ¿velocidad sostenida?, ¿se corta al subir un archivo grande?

## 5. Prueba W4 · Rendimiento y límites (punto 4)
- Primera copia de 20 a 50 GB: tiempo, CPU y red en el equipo y en el servidor.
- Dos o tres VM a la vez: carga del servidor (en este modo los datos **pasan por él**).
- Limitar el uso de red del equipo: buscá en `kopia --help` la opción de límite de subida (en el cliente de repositorio-servidor no confirmé que exista) o limitá con la política de energía/QoS de Windows.

## 6. Prueba W5 · Nube e inmutabilidad (punto 7)
Cambiá el almacenamiento del servidor a un bucket S3-compatible. Verificá: velocidad, costo de las operaciones de prueba, **y si el bucket admite bloqueo de objetos** y cómo se configura en Kopia
(`kopia repository create s3 --help`). Con bloqueo, ni un administrador comprometido puede borrar copias antes de su vencimiento.

## 7. Matriz de resultados
| # | Prueba | Esperado | Resultado | Notas |
|---|---|---|---|---|
| W1 | Copia y restauración en Windows 11, con y sin VSS | Archivos abiertos se copian con VSS | | |
| W1 | Tarea programada como SYSTEM | Corre sin sesión iniciada | | |
| W1 | Reinstalar por PXE y restaurar | Datos de vuelta, tiempo medido | | |
| W2 | Borrar, bajar retención y mantenimiento desde el equipo | Todo denegado | | |
| W2 | Credenciales del almacenamiento en el equipo | No hay | | |
| W3 | LAN, puerto abierto y Cloudflare | Anotar cuál funciona | | |
| W4 | 20 a 50 GB y varias VM a la vez | Tiempos y carga aceptables | | |
| W5 | S3 con bloqueo de objetos | Funciona y se puede configurar | | |

## 8. Criterios para pasar a B1 (servidor)
- [ ] W1 y W2 aprobadas; el VSS funciona o se decide una alternativa documentada.
- [ ] Una vía de conectividad (W3) elegida y probada con un enlace real.
- [ ] El tiempo de la primera copia y de la restauración es aceptable para un cliente de 20 equipos.
- [ ] El proveedor de almacenamiento (W5) y su costo por GB están decididos.
