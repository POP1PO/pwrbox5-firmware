# PwrBox5 para Windows y N.I.N.A.

**Español** · [English](README.en.md)

Firmware revisado (v5.1.1) para la caja de alimentación **PwrBox5** con Teensy LC, y
**PwrBox5 Control Center**: un programa para Windows con driver ASCOM Alpaca para N.I.N.A. y
panel web de control.

## Créditos

> **La PwrBox5 es un diseño de [David Allmon](https://davidallmon.com).**
> Hardware, esquema, placa (archivos KiCad) y firmware original v5.0.3:
> **https://davidallmon.com/projects/pwrbox/pwrbox5**
>
> Este repositorio se publica **con permiso de David Allmon**. Gracias, Dave, por compartir el
> proyecto y por tu ayuda.

- **Diseño original de la PwrBox5 (hardware y firmware 5.0.3):** David Allmon —
  [davidallmon.com](https://davidallmon.com)
- **Firmware 5.1.1, port a Windows, driver Alpaca, panel web y programador web:**
  Roberto Ferrando ([POP1PO](https://github.com/POP1PO))

Para construir la caja (lista de materiales, placa, esquema y montaje) consulta siempre la
[página del proyecto de David Allmon](https://davidallmon.com/projects/pwrbox/pwrbox5). Aquí
solo está el software.

---

## Qué hay en este repositorio

| Archivo | Qué es |
|---------|--------|
| `pwrctl_teensy/pwrctl_teensy.ino` | Firmware 5.1.1 para el Teensy LC (compatible con el protocolo original). |
| `programador_teensy.html` | Programador web (publicado en [pop1po.github.io/pwrbox5-firmware](https://pop1po.github.io/pwrbox5-firmware/)): carga el firmware en el Teensy desde Chrome o Edge, sin Arduino IDE. |
| `pwrbox5_alpaca.py` + `pwrbox5_panel.html` | PwrBox5 Control Center: driver Alpaca y panel web. |
| `iniciar_pwrbox5.bat` | Arranque del driver con Python (para desarrollo). |
| `.github/workflows/` | Compilación automática del firmware (`.hex`) y del programa (`.exe`). |

## Qué necesitas

- Una **PwrBox5** montada con su **Teensy LC** (ver la página de David Allmon).
- Fuente de **12 V** para la caja.
- **PC con Windows 10 u 11** conectado al Teensy por USB.
- **N.I.N.A.** (opcional) para controlar las salidas desde tus secuencias.

No hace falta instalar Python ni Arduino IDE.

## 1. Cargar el firmware 5.1.1

**Desde el navegador, sin instalar nada:**

1. Conecta el Teensy por USB y cierra PwrBox5 Control Center y N.I.N.A.
2. Abre **https://pop1po.github.io/pwrbox5-firmware/** en **Chrome o Edge** (en el PC).
3. El firmware más reciente ya viene cargado: pulsa **«Poner en modo programación»** y después
   **«Programar el Teensy»**, eligiendo el Teensy en la lista que aparece.

La página se actualiza sola con cada versión nueva del firmware y está en español e inglés.

Otras formas: descargar el `.hex` de **[Releases](../../releases)** (versión `firmware-ultimo`) y
cargarlo en esa misma página o en `programador_teensy.html`; o compilarlo con Arduino IDE +
Teensyduino, eligiendo la placa **Teensy LC**.

## 2. Instalar PwrBox5 Control Center

1. En **[Releases](../../releases)**, descarga `PwrBox5ControlCenter.exe` (versión
   `control-center-ultimo`).
2. Haz **doble clic**: se instala solo en `%LOCALAPPDATA%\Programs\PwrBox5`, se añade al arranque
   de Windows y se queda en segundo plano, sin ventanas.
3. Al abrir N.I.N.A., la PwrBox5 ya aparece en **Equipo › Interruptor › PwrBox5 (Alpaca)**.
4. El panel web se abre desde el menú Inicio («PwrBox5 Control Center») o en
   `http://localhost:11111/` (también desde el móvil o la tablet en la misma red).

> Como el `.exe` no está firmado, Windows SmartScreen puede avisar la primera vez: pulsa
> **Más información › Ejecutar de todas formas**.

**Actualizar:** abre el `.exe` nuevo igual; conserva la configuración.
**Desinstalar:** panel › Ajustes › Desinstalar.

## Qué hace el panel

- Tensión de entrada, corriente de cada salida, amperios-hora, temperatura.
- Encender y apagar cada salida, con nombres propios y encendido automático al arrancar.
- Gráficas de tensión y corriente (hasta 12 h), registro de sucesos y aviso de tensión baja.
- Modo nocturno rojo y dos idiomas: español (por defecto) e inglés.
- Funciona a la vez que N.I.N.A.

## Cambios del firmware 5.1.1 respecto al original 5.0.3

El protocolo sigue siendo compatible.

- EEPROM: se comprueba la firma, así una EEPROM vacía ya no enciende las 8 salidas al arrancar; la
  búsqueda de la última copia tolera el desbordamiento del número de secuencia; se inicializa la
  librería.
- `ERA#` también pone a cero las opciones en RAM.
- Temporizadores inmunes al desbordamiento de `millis()` (49,7 días).
- `PAH#` ahora responde y permite fijar el acumulador.
- `PWR`/`PWA` rechazan el canal 8 (solo medida) y aceptan 0/1, ON/OFF, TRUE/FALSE.
- Lectura del puerto serie sin bloqueos ni desbordamiento; se ignora `\r`.
- Corriente: promedio de 16 muestras por hardware, corrección automática del cero con la salida
  apagada, y las salidas apagadas marcan 0 A (`ADC?` sigue dando el valor bruto).
- Sin 12 V en la entrada (menos de 6 V) todas las corrientes marcan 0.
- Amperios-hora integrados con el tiempo real transcurrido.
- El tiempo de funcionamiento ya no se limita a 255 horas.
- Ya no hace falta modificar `boards.txt`: los decimales se formatean sin `printf("%f")`.
- Nuevo comando `ALL?`, que devuelve todas las medidas en una línea.
- Compila con el compilador actual de Teensy (GCC 15).

## Nota de hardware: salida fija de 12 V

Sin Raspberry Pi no hace falta el convertidor de alimentación (U10), como indica David Allmon. En
este montaje su hueco se usa como **salida de 12 V siempre encendida** para el PC: el `IN` de U10
va soldado a masa, y se conecta en los pines 1 (+VIN) y 2 (−VIN) del hueco de U11. El canal 8
mide su corriente (en Ajustes, «Poner a cero» con esa salida sin consumo). Es opcional.

## Seguridad

El panel no tiene contraseña: úsalo solo en tu red de casa.

## Licencia

**Creative Commons Reconocimiento-NoComercial 4.0 Internacional (CC BY-NC 4.0)**: puedes usar,
copiar y modificar este software citando a sus autores (David Allmon por el diseño original y
Roberto Ferrando por esta versión), **sin uso comercial**. Ver [LICENSE](LICENSE).

El diseño de hardware de la PwrBox5 pertenece a David Allmon; consulta su página para sus
condiciones de uso.
