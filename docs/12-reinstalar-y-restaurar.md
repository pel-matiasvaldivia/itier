# 12 · Reinstalar un equipo y restaurar sus datos

Para un equipo roto, robado o que se renueva. Kopia respalda **archivos** (`C:\Users`), no la máquina entera: se reinstala Windows con el
despliegue desatendido de iTiers y después se traen los datos. **Probar primero en una VM** (ver `11-guia-laboratorio-kopia-windows.md`, W1).

## Antes de empezar
- Tené a mano la clave del repositorio del cliente (consola → Copias de seguridad → «Ver clave del repositorio») solo si vas a restaurar **desde otra computadora**; en el flujo normal no hace falta.
- Confirmá en la consola que el equipo tiene una copia reciente (`/clientes/<cliente>/backup`).

## Pasos
1. **Autorizar la reinstalación.** Consola → cliente → Copias de seguridad → fila del equipo → **Reinstalar**. Vale 24 h y una sola vez. Sin esto el instalador no puede volver a dar de alta un equipo con el mismo nombre (devuelve 409).
2. **Reinstalar Windows** con el paquete de despliegue (`09-guia-laboratorio-despliegue.md`): por pendrive (Ventoy) o por red (PXE). Para un equipo en uso, `reinstalar-por-red.ps1` lo deja arrancando por red una sola vez.
   - **Mantené el mismo nombre de equipo** (el prefijo + número de serie lo conserva). Si cambia, queda como equipo nuevo y las copias viejas siguen bajo el nombre anterior (ver más abajo).
3. **El instalador de iTiers** corre al primer inicio: al volver a pedir su alta recibe credenciales nuevas (las anteriores dejan de servir) y reprograma la copia diaria.
4. **Restaurar** (PowerShell como Administrador en el equipo):
   ```powershell
   & "C:\Program Files\iTier\kopia\restaurar.ps1" -Listar          # copias disponibles
   & "C:\Program Files\iTier\kopia\restaurar.ps1"                   # todo, en C:\Restauracion-iTier
   & "C:\Program Files\iTier\kopia\restaurar.ps1" -Carpeta ceci     # solo el perfil de «ceci»
   ```
   El script trae la **última** copia a `C:\Restauracion-iTier`, sin pisar nada. Revisá y copiá a los perfiles nuevos (el usuario debe iniciar sesión una vez para que Windows cree su perfil).
5. Anotá el tiempo total (autorizar → datos de vuelta) en la tabla del laboratorio.

## Equipo con otro nombre / equipo robado
- **Otro nombre:** las copias están bajo el nombre viejo y el equipo nuevo no puede leerlas. Restaurá desde una computadora de soporte con la clave del repositorio (sección siguiente) y `kopia snapshot list --all`. Mejor evitarlo: conservar el nombre.
- **Robado o perdido:** **Revocar** el equipo en la consola: deja de poder copiar y leer. Las copias quedan hasta que venzan por retención.

## Si se pierde la consola
Con la clave del repositorio (guardada fuera de la consola) y acceso al almacenamiento del servidor de backup se restaura con `kopia` desde cualquier computadora:
`kopia repository connect filesystem --path <ruta del repo>` (o `s3`) con esa clave, y `kopia restore <id> <destino>`. Probar esto una vez por trimestre.

## Qué no cubre
Programas instalados, configuración de Windows y archivos fuera de `C:\Users`. Es backup de datos, no de imagen del sistema.
