# Firmware PwrBox5 v5.1.0 (Teensy LC)

Hardware y firmware original: David Allmon — https://davidallmon.com/projects/pwrbox/pwrbox5
Revisión 5.1.0: Roberto Ferrando

## Obtener el .hex sin Arduino IDE

1. Crea un repositorio en GitHub y sube esta carpeta tal cual
   (`pwrctl_teensy/` y `.github/`).
2. GitHub compila solo. Ve a la pestaña **Actions**, abre la última
   ejecución y descarga **firmware-pwrbox5-teensyLC** (un .zip con el .hex).
3. Abre `programador_teensy.html` en Chrome o Edge y sigue los 3 pasos.

Si quieres recompilar sin cambiar nada: Actions → "Compilar firmware PwrBox5"
→ **Run workflow**.

## PwrBox5 Control Center (driver 2.0)

Dos formas de usarlo:

- **Programa para Windows** (recomendado): descarga `PwrBox5ControlCenter.exe` de
  *Releases* («PwrBox5 Control Center para Windows») y ábrelo con doble clic. **Se
  instala solo** en `%LOCALAPPDATA%\Programs\PwrBox5`, se configura para arrancar
  con Windows y se queda funcionando en segundo plano, sin ventanas ni navegador:
  al abrir N.I.N.A. la PwrBox5 ya aparece en Equipo › Interruptor. El panel web
  está en el menú Inicio («PwrBox5 Control Center»). Para actualizar, abre el
  `.exe` nuevo igual: sustituye al anterior y conserva la configuración. Para
  quitarlo: panel › Ajustes › Desinstalar.
- **Con Python**: `pwrbox5_alpaca.py` + `pwrbox5_panel.html` en la misma carpeta y
  `iniciar_pwrbox5.bat` (necesita `pip install pyserial`).

El Teensy se busca solo por USB (o se elige el puerto en Ajustes). En **Ajustes**:
idioma (español por defecto, o inglés), **Iniciar con Windows**, **Cerrar el
programa** y **Desinstalar**.

- Es el único programa que abre el puerto COM del Teensy; lo mantiene abierto y
  vuelve a conectar solo si se pierde.
- **Panel web**: http://localhost:11111/ (también desde el móvil o la tablet en la
  misma red; la dirección sale en la ventana del driver). Lecturas, salidas con
  arranque automático, gráficas de tensión y corriente (hasta 12 h), sucesos,
  modo nocturno rojo y ajustes (nombres, salidas visibles, aviso de tensión baja).
- **N.I.N.A.**: Equipo › Interruptor › PwrBox5 (Alpaca), igual que antes. El panel
  y N.I.N.A. funcionan a la vez.
- Necesita el firmware 5.1.0 o posterior (comando `ALL?`).
- **Salida fija de 12 V** (driver 2.1): la del hueco del convertidor del Raspberry
  Pi (U10, con su `IN` soldado a masa: siempre encendida, no depende del Teensy).
  Se conecta en los pines 1 (+VIN) y 2 (−VIN) del hueco de U11. El canal 8 mide su
  corriente: en Ajustes, «Poner a cero» con esa salida sin consumo.
- El panel no tiene contraseña: úsalo solo en tu red de casa.
