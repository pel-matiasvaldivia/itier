# 10 · Hoja de ruta de brechas (frente a suites de MSP como Kaseya)

Origen: comparación del folleto «Portafolio Kaseya · LATAM» con lo que iTiers hace hoy (diciembre de 2026). Complementa
`06-roadmap.md` (fases del agente de IA) y no lo reemplaza. **Las estimaciones de esfuerzo son orientativas (mías) y se ajustan
cuando haya laboratorio y datos reales.** Esfuerzo: **S** = días, **M** = 2 a 6 semanas, **L** = más de 6 semanas, por una persona.

## Principios
1. **No competir con la suite entera.** Cerrar primero lo que el cliente nota enseguida (parches, backup, seguridad básica);
   lo demás, con terceros.
2. **Construir lo que está pegado a lo que ya tenemos** (inventario, tickets, acceso remoto, despliegue) y **aliarse** en lo que
   exige personas o infraestructura grande (SOC, EDR avanzado, capacitación).
3. **Cada ítem sale con criterio de salida verificable y una prueba en laboratorio**, como en `06-roadmap.md`.

## Resumen por horizonte

| Horizonte | Objetivo | Ítems |
|---|---|---|
| **H0 · Desbloqueo** (0 a 4 semanas) | Que lo que ya existe se pueda instalar y vender sin fricción | H0-1 Firma de los instaladores y del agente de Mesh · H0-2 Validar despliegue por pendrive y por red en laboratorio |
| **H1 · Lo básico de un RMM y backup** (1 a 3 meses) | Cerrar las dos brechas más visibles | H1-1 Parches de Windows · H1-2 **Backup con Kopia** (B0 a B3) · H1-3 Antivirus: estado y gestión de Defender |
| **H2 · Operación del MSP** (3 a 6 meses) | Documentar, contratar y facturar | H2-1 Documentación y contraseñas · H2-2 Contratos y facturación · H2-3 Reportes de riesgo de TI |
| **H3 · Seguridad ampliada** (6 a 12 meses) | Subir de nivel sin armar un SOC | H3-1 Vulnerabilidades · H3-2 Seguridad de Microsoft 365/Google · H3-3 Capacitación en phishing · H3-4 EDR/SIEM (evaluar) · H3-5 MDR con un aliado · H3-6 Agente de IA en producción |

---

## H0 · Desbloqueo

### H0-1 · Firma de código (esfuerzo **S** técnico + trámite del certificado)
- **Por qué:** Windows 11 con Smart App Control bloquea el agente de Mesh (firmado con certificado propio) y Edge advierte sobre el
  instalador. Sin esto, el producto falla en la mayoría de los clientes nuevos.
- **Alcance:** certificado de firma de código + firma en la nube; `MESH_EXTERNAL_SIGNJOB` (ya soportado); firmar el instalador
  (`.exe`/`.msi` empaquetado).
- **Criterio de salida:** instalación limpia en un Windows 11 con Smart App Control activo, sin avisos ni bloqueos.
- **Depende de:** compra y validación del certificado (días o semanas).

### H0-2 · Validar el despliegue de Windows en laboratorio (esfuerzo **S**)
- Seguir `09-guia-laboratorio-despliegue.md` y anotar los resultados. Hoy el despliegue desatendido y el script de reinstalación
  no se probaron en equipos reales.
- **Criterio de salida:** pruebas A y B de la guía aprobadas dos veces seguidas.

---

## H1 · Lo básico de un RMM y backup

### H1-1 · Gestión de parches de Windows (esfuerzo **M**)
- **Brecha:** Kaseya la incluye en el RMM; iTiers no tiene nada.
- **Alcance mínimo:** ver parches pendientes por equipo (inventario), política de instalación por cliente (ventana de
  mantenimiento, reinicios), instalación vía script por el agente de Mesh, reporte de cumplimiento y alerta si un equipo lleva N
  días sin actualizar.
- **Decisión pendiente:** script propio (PSWindowsUpdate o la API de Windows Update) frente a Windows Update for Business/Intune.
- **Criterio de salida:** 3 equipos de prueba con parches instalados fuera de horario y reporte correcto en la consola.

### H1-2 · Backup de equipos con Kopia (esfuerzo **L**, en etapas) — ver `adr/ADR-0012-backup-con-kopia.md`
| Etapa | Qué se hace | Criterio de salida |
|---|---|---|
| **B0 · Laboratorio** (S/M) · *servidor en Linux hecho* | Instalar Kopia en Windows 11 con VSS; servidor de repositorio con ACL `APPEND`; conectividad (Cloudflare o puerto propio); restauración real; API del servidor | Los 7 puntos «a verificar» del ADR resueltos y documentados. **Hecho:** servidor, permisos, aislamiento, deduplicación, mantenimiento, restauración y monitoreo (`deploy/backup/lab/probar-servidor.sh`, 20 comprobaciones). **Falta:** Windows/VSS, conectividad, rendimiento, PXE+restauración y nube (`11-guia-laboratorio-kopia-windows.md`) |
| **B1 · Servidor** (M) · *hecho en Linux con disco local* | Servicio de backup (contenedor) separado del VPS principal, un repositorio y un usuario de servidor por cliente, TLS, claves cifradas en la consola, mantenimiento programado | Alta de un cliente de prueba y backup/restauración de un equipo. **Hecho:** `deploy/backup/` (backupd, imagen, compose, 34 comprobaciones). **Falta:** probar la imagen en un servidor, S3, y guardar la clave cifrada en la consola (B3) |
| **B2 · Agente** (M) — *hecho, falta probar en Windows* | Módulo opcional del instalador de Windows: descarga verificada de Kopia, conexión al servidor, política por defecto (diaria, zstd, exclusiones, VSS), tarea programada | Un equipo nuevo queda respaldado sin tocarlo, tras instalar |
| **B3 (hecho) · Consola** (M) | Pantalla «Backups» por cliente (último backup, tamaño, errores), alerta/ticket si pasa más de N horas sin respaldar, guía de restauración, reporte mensual | Un equipo que deja de respaldar genera un ticket solo |
| **B4 · Reinstalar y restaurar** (S) · *hecho, falta cronometrarlo en Windows* | Procedimiento documentado: reinstalar por PXE y restaurar datos con Kopia | Equipo reinstalado con sus datos en una prueba cronometrada |
| **B5 · Modo S3 por cliente** (M) · *hecho, falta bucket real y Windows* | Panel por cliente para un bucket S3, repositorio y clave por equipo, informe de estado desde el equipo | Equipo respaldado directo en el bucket sin pasar por el VPS ni el túnel |
- **No cubre:** Microsoft 365/Google (H3-2), imagen completa de servidores (BCDR; evaluar reventa).
- **Costo para el cliente:** servicio adicional con cargo [a definir: por equipo y/o por GB]; hay que sumar el costo del almacenamiento.

### H1-3 · Antivirus: estado y gestión de Microsoft Defender (esfuerzo **M**)
- **Brecha:** hoy solo se lee el estado del antivirus que ya trae el equipo (por el inventario).
- **Alcance:** exigir que Defender esté activo y al día, reportar amenazas detectadas, forzar análisis y actualización de firmas
  por script, alerta por equipos sin protección o con firmas viejas.
- **Criterio de salida:** un equipo con Defender apagado genera una alerta y se puede corregir desde la consola.

---

## H2 · Operación del MSP

### H2-1 · Documentación y contraseñas (esfuerzo **M**)
- **Brecha:** equivalente a IT Glue. Hoy hay activos y personas, pero no gestor de contraseñas ni documentación de procedimientos.
- **Alcance:** base de conocimiento por cliente (exponer la de GLPI en la consola) y gestor de contraseñas integrado.
- **Decisión pendiente:** integrar una herramienta abierta de contraseñas (por ejemplo Vaultwarden, que no verifiqué) o construirla
  sobre el cifrado que ya usa la consola. Un gestor de contraseñas es un componente crítico de seguridad: no se improvisa.

### H2-2 · Contratos y facturación (esfuerzo **M**)
- **Brecha:** equivalente a lo que Autotask hace además de los tickets. iTiers ya tiene horas, tarifas y rentabilidad.
- **Alcance:** contrato por cliente (plan, equipos incluidos, valor), cálculo mensual según el modelo de precios (cargo fijo + tramos
  por equipo), exportación para facturar y alerta de desvío (equipos conectados frente a contratados).
- **Criterio de salida:** el cierre del mes de un cliente de prueba sale correcto sin planilla.

### H2-3 · Reportes de riesgo de TI (esfuerzo **M**)
- **Brecha:** equivalente a Network Detective. Útil para prospectar y para revisiones trimestrales.
- **Alcance:** informe por cliente con inventario, antigüedad de equipos y Windows, parches, antivirus, backups, discos y
  hallazgos, en PDF presentable. Se arma con datos que ya existen.

---

## H3 · Seguridad ampliada (evaluar; mucho depende de aliados)

| Ítem | Brecha | Enfoque propuesto | Esfuerzo |
|---|---|---|---|
| **H3-1 Vulnerabilidades** | VulScan, vPenTest | Evaluar una herramienta abierta de escaneo en el appliance del cliente; **no** construir pentest automático | M a L |
| **H3-2 Seguridad de Microsoft 365/Google y backup SaaS** | SaaS Alerts, SaaS Protection, backup de Entra ID | Alertas de inicios de sesión sospechosos con la API de cada nube (ya hay conexión); backup de correo y archivos vía un **tercero** (Kopia no lo cubre) | M a L |
| **H3-3 Capacitación en phishing** | BullPhish ID | Aliarse o evaluar una herramienta abierta de simulación | M |
| **H3-4 EDR/SIEM** | Datto EDR, anti-ransomware | **Evaluar** una plataforma abierta (por ejemplo Wazuh, sin verificar) en laboratorio; el costo operativo puede ser alto | L |
| **H3-5 MDR / SOC 24/7** | MDR | **Solo con un aliado**: iTiers no arma un SOC | — |
| **H3-6 Agente de IA en producción** | Kaseya Intelligence | Seguir `06-roadmap.md`: piloto con un cliente en L0/L1 antes de vender | L |

## Lo que no vamos a construir
- SOC propio, pentest automático propio, BCDR de imagen completa de servidores, seguridad de correo con IA. Se ofrecen, si el cliente
  los pide, mediante aliados o reventa.

## Decisiones que necesita el dueño del producto
1. **Dónde y con quién se almacenan los backups** (proveedor de almacenamiento, país, quién paga y cómo se traslada al precio).
2. **Cuánto cobrar el backup** (por equipo, por GB o ambos) y si entra en alguna capa o va siempre como adicional.
3. **Certificado de firma de código:** proveedor y plazo (bloquea H0-1).
4. **Qué brechas se atacan con aliados** (H3) y con quiénes.
5. **Capacidad:** esta hoja de ruta supone una persona dedicada; con menos, H2 y H3 se desplazan.

## Riesgos
- Prometer backup antes de B0: es la funcionalidad donde un error cuesta más (datos perdidos).
- Mantener demasiadas piezas con poca gente: cada herramienta nueva suma actualizaciones, soporte y seguridad.
- Depender de VSS por script en Windows: validar a fondo.
- Precios: el backup tiene costo variable (almacenamiento) que el modelo de precios actual no contempla.
