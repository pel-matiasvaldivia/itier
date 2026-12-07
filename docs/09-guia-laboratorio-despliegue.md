# 09 · Guía de laboratorio: despliegue desatendido de Windows por la red (PXE) con una VM

Sirve para **probar de punta a punta, sin tocar un equipo de un cliente**, lo que genera la consola en
*Clientes → Instaladores → Despliegue de Windows*: la plantilla desatendida (modo «Por la red», con iVentoy) y el script
`reinstalar-por-red.ps1` que deja un equipo en uso arrancando por PXE una sola vez.

> ⚠ Nada de esto se probó todavía en un entorno real. **Esta guía es justamente esa prueba.** Anotá los resultados
> en la matriz del final y no lo lleves a un cliente hasta que pasen todas las pruebas obligatorias.

## 0. Qué se valida

| # | Pregunta | Prueba |
|---|---|---|
| 1 | ¿iVentoy arranca una VM por red y toma la plantilla sin que nadie toque nada? | Prueba A |
| 2 | ¿La instalación desatendida deja Windows con la cuenta local, el nombre y los agentes de iTiers? | Prueba A |
| 3 | ¿El script encuentra la entrada de red del firmware y fija el arranque por red **una sola vez**? | Prueba B |
| 4 | ¿Se reinstala solo y no entra en bucle? | Prueba B |
| 5 | ¿Funciona lanzado desde MeshCentral? | Prueba C (opcional) |

## 1. Qué necesitás

- Un equipo anfitrión con **16 GB de RAM** y unos 150 GB libres, con virtualización habilitada.
- Un hipervisor con VM **UEFI**: Hyper-V (generación 2), VMware Workstation/Player, Proxmox o KVM con OVMF.
  VirtualBox es el más problemático para arranque UEFI por red: no lo recomiendo para esta prueba.
- La **ISO oficial de Windows 11** (la edición de evaluación de Microsoft sirve para el laboratorio).
- **iVentoy** (iventoy.com). Para laboratorio y pruebas internas alcanza la edición gratuita, pero la gratuita **no permite uso comercial**:
  leé el archivo de licencia que viene en la descarga y, para clientes, usá la Pro.
- Acceso a la consola de iTiers (`app.itiers.io`) con un cliente de prueba creado.
- Salida a internet para la VM cliente (los agentes de iTiers se bajan al primer inicio de sesión).

## 2. Armar la red aislada

La idea: una red **sin tu router real**, donde el servidor PXE es el único DHCP. Así no interferís con ninguna red de verdad.

| Hipervisor | Qué crear |
|---|---|
| Hyper-V | Un conmutador virtual **interno** (o privado) llamado `lab-pxe`, y otro **externo/NAT** para salir a internet |
| VMware | Una red **host-only** (VMnet2) con el **DHCP de VMware apagado** (Virtual Network Editor), y una NIC NAT para internet |
| Proxmox / KVM | Un puente (`vmbr1`) sin salida, y otro con NAT |

Dirección sugerida: `192.168.56.0/24`; el servidor PXE en `192.168.56.10` (IP fija).

⚠ Nunca pongas el servidor PXE con DHCP en tu red de verdad: dos DHCP en una misma red la rompen.

## 3. VM servidor (iVentoy)

1. Creá una VM (o usá el anfitrión) con **Windows o Linux x86_64**, 2 vCPU, 4 GB de RAM y unos 20 GB de disco.
   Conectala a `lab-pxe` con IP fija `192.168.56.10`.
2. Instalá iVentoy siguiendo su documentación y abrí su panel web (la dirección y el puerto los muestra iVentoy al iniciar).
3. En su configuración de red elegí la IP `192.168.56.10` y, como la red es aislada, el **modo servidor DHCP propio**
   con un rango (por ejemplo `192.168.56.100` a `192.168.56.150`).
4. Copiá la **ISO de Windows 11** a su carpeta de ISOs y verificá que aparezca en el panel.
5. Abrí en el firewall del servidor lo que iVentoy pida (DHCP, TFTP, HTTP, el panel). Los puertos exactos están en su documentación.

## 4. Generar el paquete en la consola

1. En la consola: cliente de prueba → *Instaladores* → **Despliegue de Windows (Ventoy)**.
2. Elegí **«Por la red»** y completá:
   - **ISO**: el nombre exacto del archivo de la ISO.
   - **Edición**: el nombre exacto de la imagen que trae la ISO (por ejemplo `Windows 11 Pro`).
   - **Prefijo del equipo**: `LAB`.
   - **Clave temporal** del administrador local (anotala: no se guarda).
   - **Instalar los agentes de iTiers**: marcado. Enlace de **1 día** y **5 equipos**.
   - **Saltear requisitos de Windows 11**: marcado, porque una VM sin TPM no los cumple (o habilitá vTPM en la VM).
   - Marcá la confirmación de borrado y descargá el ZIP.
3. Del ZIP, el archivo `iventoy/itier-<cliente>-win11.xml` es la plantilla desatendida.
4. En el panel de iVentoy, en la parte de **instalación automática (Auto Install)**, cargá esa plantilla y asociala a la ISO.
   Dejá configurada la **selección automática** (ISO + plantilla) con espera corta: si queda en un menú esperando que alguien elija, el equipo no avanza.
   Los nombres exactos de los menús cambian con la versión de iVentoy: guiate por su documentación.

## 5. VM cliente

Creá una VM nueva con estas características:

- **UEFI** (Hyper-V: generación 2; VMware: firmware UEFI) con **Secure Boot desactivado** para la primera prueba.
- 2 vCPU, **4 GB de RAM**, disco de **64 GB**.
- NIC 1 en `lab-pxe`; NIC 2 con NAT/internet. En Hyper-V, el orden de arranque debe poner la **red primero** en la primera prueba.
- Tarjeta de red compatible con PXE UEFI (en VMware: `e1000e`).

## 6. Prueba A · Instalación desatendida desde cero

1. Con la VM cliente **vacía**, encendela. Debe arrancar por red, recibir IP de `192.168.56.x` y cargar iVentoy.
2. Debe elegir sola la ISO y la plantilla (sin que toques nada) e instalar Windows.
3. Al primer inicio entra sola con la cuenta local y, durante unos minutos, instala los agentes de iTiers. Después reinicia.
4. Verificá en la VM, al terminar:

| Verificación | Esperado |
|---|---|
| Se reinstaló sin intervención | Nadie tocó el teclado |
| Idioma, teclado y zona horaria | Argentina |
| Usuario local | El que definiste; pide cambiar la clave al entrar |
| Nombre del equipo | `LAB-<serie>` (puede ser `LAB-` con letras si la VM no tiene serie) |
| `C:\ProgramData\iTier\despliegue.log` | Dice que el instalador de iTiers se descargó |
| `C:\ProgramData\iTier\instalador.log` | Termina en «Fin - estado ok» (el agente de Mesh puede fallar si hay Smart App Control) |
| En GLPI | El equipo aparece en la entidad del cliente |
| En iTiers → Equipos | Aparece reportando |

Si algo falla acá, no sigas a la Prueba B: anotá el error y revisá la sección 9.

## 7. Prueba B · Reinstalar un equipo en uso con el script

Usá la misma VM, ya instalada (o cualquier VM UEFI con Windows).

1. En la VM, abrí **PowerShell como administrador** y copiá allí `reinstalar-por-red.ps1` (se descarga de la misma pantalla de la consola).
2. **Solo verificar** (no cambia nada):
   ```powershell
   .\reinstalar-por-red.ps1 -SoloVerificar
   ```
   Esperado: una lista de entradas de arranque por red, con puntaje. La primera debe ser la de PXE IPv4. Si dice que no hay entradas, mirá la sección 9.
3. **Sin reiniciar**, fijar el arranque:
   ```powershell
   .\reinstalar-por-red.ps1 -Confirmo -Motivo "LAB-1" -NoReiniciar
   ```
   Verificá:
   ```powershell
   bcdedit /enum '{fwbootmgr}'
   ```
   Debe verse una línea `bootsequence` con el identificador de la entrada de red.
4. **Cancelar y reintentar con cuenta regresiva**: ejecutá de nuevo sin `-NoReiniciar` y, durante la cuenta, corré `shutdown /a`. El equipo **no** debe reiniciarse.
5. **Reinstalar de verdad**: volvé a ejecutarlo sin cancelar. Esperado: reinicia, arranca por red, se reinstala solo como en la Prueba A.
6. **Que no entre en bucle**: después de la reinstalación, reiniciá la VM una vez más. Debe arrancar **desde el disco**, no por red.

| Verificación | Esperado |
|---|---|
| `-SoloVerificar` no modifica nada | `bcdedit /enum '{fwbootmgr}'` no muestra `bootsequence` |
| Sin `-Confirmo` o sin `-Motivo` | Se rechaza y no cambia nada |
| `shutdown /a` | Cancela el reinicio |
| Arranque por red una sola vez | El segundo reinicio ya es desde el disco |
| `C:\ProgramData\iTier\reinstalar.log` | Registra equipo, usuario y motivo |

## 8. Prueba C (opcional) · Lanzado desde MeshCentral

Con la VM ya reinstalada y con el agente de Mesh funcionando (si Smart App Control lo bloquea, desactivalo en esta VM de prueba):

1. En `mesh.itiers.io`, abrí el equipo y usá **Ejecutar comandos** (PowerShell).
2. Pegá el script, o ejecutá el archivo que subiste, con `-Confirmo -Motivo "LAB-2"`.
3. Verificá lo mismo que en la Prueba B. Anotá si la salida llega a Mesh y qué tan rápido se corta la conexión al reiniciar.

## 9. Problemas frecuentes

| Síntoma | Causa probable | Qué probar |
|---|---|---|
| La VM no recibe IP | Dos DHCP, red equivocada o DHCP de iVentoy apagado | Revisar que solo iVentoy entregue DHCP en `lab-pxe` y que la NIC esté en esa red |
| Arranca por red pero cae a Windows | La entrada de red no es la primera o falla PXE | Poner la red primera en el firmware; revisar los registros de iVentoy |
| Se queda en un menú de iVentoy | Falta la selección automática | Configurar ISO y plantilla por defecto con espera corta |
| `-SoloVerificar`: «no hay entrada de arranque por red» | El firmware no publica la entrada | Habilitar *Network Stack*/PXE en el firmware; en Hyper-V, confirmar que la VM tenga NIC y arranque por red |
| `-SoloVerificar` lista varias | Normal | El script elige la de mejor puntaje (PXE IPv4) |
| Secure Boot impide cargar el PXE | El cargador no está firmado para esa plantilla | Desactivar Secure Boot en la VM |
| Setup se detiene pidiendo clave | Retail sin clave de producto | Completar «clave de producto» al generar el paquete |
| Setup dice que no encuentra la edición | Nombre de la imagen distinto | Ver el nombre exacto con `dism /Get-WimInfo /WimFile:install.wim` y regenerar |
| Los agentes no se instalan | La VM no tiene internet o venció el enlace | Revisar la NIC 2; generar un paquete nuevo |
| El agente de Mesh falla con «Control de aplicaciones» | Smart App Control | Desactivarlo en la VM de prueba (ver README de `consola/`) |
| Windows 11 no instala por requisitos | Sin TPM o Secure Boot | Marcar «Saltear requisitos» al generar, o habilitar vTPM |

## 10. Criterios para llevarlo a un cliente

- [ ] Prueba A pasó dos veces seguidas.
- [ ] Prueba B pasó: arranque por red una sola vez, sin bucle y con cancelación.
- [ ] En hardware **físico** (un equipo real de laboratorio, UEFI) `-SoloVerificar` encuentra la entrada de red.
- [ ] Se probó con la clave de BitLocker guardada y un respaldo previo.
- [ ] Hay una persona presente la primera vez en el cliente.
- [ ] Se leyó la licencia de iVentoy y, para uso comercial, se compró la Pro.
- [ ] El servidor PXE se apaga al terminar la tanda.

## 11. Limpieza

- Apagá y borrá las VM de prueba.
- Borrá el ZIP descargado y la plantilla `.xml`: tienen la clave temporal en texto claro.
- Revocá o dejá vencer el enlace de agentes; no queda uso activo.
- En la consola, la auditoría conserva quién generó el paquete y cuándo (sin la clave).

## 12. Qué reportar si algo falla

Para poder ayudarte, juntá:
1. La captura de la pantalla donde se detuvo la VM.
2. `C:\ProgramData\iTier\despliegue.log`, `instalador.log` y `reinstalar.log`.
3. La salida de `.\reinstalar-por-red.ps1 -SoloVerificar` y de `bcdedit /enum firmware`.
4. El hipervisor y su versión, y si la VM es UEFI con Secure Boot activado o no.
5. La versión de iVentoy y su registro (no incluyas la clave temporal ni el enlace de agentes completo).
