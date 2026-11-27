#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
PwrBox5 -> ASCOM Alpaca Switch driver para Windows / N.I.N.A.
Autor del puerto: Roberto Ferrando
Hardware y firmware originales: David Allmon (davidallmon.com, PwrBox5)

Habla con el Teensy LC por el puerto serie USB (protocolo de texto del
firmware powerctl_teensy.ino v5) y:
  - expone un dispositivo "Switch" Alpaca que N.I.N.A. descubre solo;
  - sirve un panel web (http://localhost:11111/) con lecturas, puertos,
    gráficas e historial, que funciona a la vez que N.I.N.A.

Es el único programa que abre el puerto COM: lo mantiene abierto y vuelve a
conectar solo si se pierde.

Requisitos: Python 3.8+ y pyserial  (pip install pyserial)
Uso:        python pwrbox5_alpaca.py            (busca el Teensy solo)
            python pwrbox5_alpaca.py --port COM3
            --inicio  arranque con Windows (no abre el navegador)
"""
import argparse
import collections
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

import serial  # pyserial

DRIVER_VERSION = "2.3.0"
APP_NAME = "PwrBox5 Control Center"
FROZEN = getattr(sys, "frozen", False)            # True dentro del .exe
BASE_DIR = os.path.dirname(os.path.abspath(sys.executable if FROZEN else __file__))
RES_DIR = getattr(sys, "_MEIPASS", BASE_DIR)       # recursos empaquetados en el .exe
CONFIG_FILE = os.path.join(BASE_DIR, "pwrbox5_config.json")
LOG_FILE = os.path.join(BASE_DIR, "pwrbox5.log")
# El panel se busca primero junto al programa (para poder retocarlo) y si no,
# el que va dentro del .exe.
PANEL_FILE = next((f for f in (os.path.join(BASE_DIR, "pwrbox5_panel.html"),
                               os.path.join(RES_DIR, "pwrbox5_panel.html")) if os.path.exists(f)),
                  os.path.join(BASE_DIR, "pwrbox5_panel.html"))
TEENSY_VID, TEENSY_PID = 0x16C0, 0x0483           # Teensyduino "USB Serial"
DEFAULT_CONFIG = {
    "idioma": "es",             # "es" o "en"
    "puerto": "auto",           # "auto" busca el Teensy; o "COM3", etc.
    "abrir_navegador": False,   # abrir el panel al arrancar (además del acceso del menú Inicio)
    "port_names": [f"Puerto {i + 1}" for i in range(8)],
    "ocultos": [],              # puertos que el panel no muestra (0-7)
    "aviso_vin_min": 11.5,      # aviso de tensión baja en el panel (V)
    "pc_nombre": "PC",          # salida fija de 12 V (hueco del convertidor del Pi)
    "pc_visible": True,
    "pc_offset_a": 0.0,         # desfase de cero del canal 8, medido con el PC apagado
}

POLL_S = 2.0                    # cada cuánto se lee la caja
HIST_STEP_S = 5.0               # un punto de historial cada 5 s
HIST_HOURS = 12                 # horas de historial en memoria
VIN_PRESENT = 6.0               # por debajo: no hay 12 V conectados


# --------------------------------------------------------------------------
# Textos (español por defecto; inglés opcional)
# --------------------------------------------------------------------------
TEXTOS = {
    "es": {
        "puerto_def": "Puerto {n}",
        "sw_desc": "Salida 12V {n}",
        "sw_cur": "Corriente {nombre} (A)", "sw_cur_desc": "Corriente puerto {n}",
        "sw_pc_desc": "Salida fija de 12 V (siempre encendida)",
        "sw_total": "Corriente total (A)", "sw_total_desc": "Corriente total",
        "sw_vin": "Tensión entrada (V)", "sw_vin_desc": "Tensión de entrada",
        "sw_aht": "Amperios-hora total", "sw_aht_desc": "Ah acumulados",
        "sw_tmp": "Temperatura CPU (°C)", "sw_tmp_desc": "Temperatura del Teensy",
        "conectado": "Conectado a {puerto} (firmware {fw})",
        "sin_conexion": "Sin conexión con {puerto}: {error}",
        "no_teensy": "no se encuentra el Teensy (¿está enchufado por USB?)",
        "sin_all": "el firmware no tiene ALL? (hace falta la versión 5.1.0 o posterior)",
        "on": "{nombre}: encendido", "off": "{nombre}: apagado",
        "sin12": "Sin alimentación de 12 V", "con12": "Alimentación de 12 V presente ({v:.2f} V)",
        "vin_baja": "Tensión baja: {v:.2f} V (aviso por debajo de {lim:.1f} V)",
        "nina_on": "N.I.N.A. conectado", "nina_off": "N.I.N.A. desconectado",
        "auto_on": "{nombre}: arranque automático activado",
        "auto_off": "{nombre}: arranque automático desactivado",
        "reset": "Contadores puestos a cero (tiempo y amperios-hora)",
        "ajustes": "Ajustes guardados",
        "pc_cero": "Salida fija: cero calibrado ({off:.3f} A de desfase)",
        "pc_cero_off": "Salida fija: corrección de cero quitada",
        "pc_cero_alto": "el canal marca {off:.2f} A: ¿está el PC encendido? Hay que poner a cero "
                        "con la salida fija sin consumo",
        "sin_caja": "sin conexión con la caja",
        "inicio_on": "Arranque con Windows activado", "inicio_off": "Arranque con Windows desactivado",
        "inicio_solo_win": "el arranque automático solo se puede configurar en Windows",
        "cerrando": "Programa cerrado desde el panel",
        "ya_abierto": "El driver PwrBox5 ya está abierto (responde en el puerto {port}).",
        "ya_abierto2": "Usa esa ventana, o abre el panel: http://localhost:{port}/",
        "puerto_ocupado": "ERROR: el puerto {port} ya está en uso.",
        "intro": "Pulsa Intro para salir...",
        "panel": "Panel:  http://localhost:{port}/   (Teensy: {puerto})",
        "movil": "Desde el móvil o la tablet (misma red): http://{ip}:{port}/",
        "nina_ayuda": "N.I.N.A.: Equipo > Interruptor > PwrBox5 (Alpaca).  Ctrl+C para salir.",
        "sin_panel": "No encuentro pwrbox5_panel.html: ponlo en la misma carpeta que el programa.",
        "inst_ok": "PwrBox5 Control Center está instalado y funcionando en segundo plano.\n\n"
                   "Se iniciará solo con Windows. En N.I.N.A. lo encontrarás en "
                   "Equipo > Interruptor > PwrBox5 (Alpaca).\n\n"
                   "El panel web, si lo quieres ver, está en el menú Inicio: «PwrBox5 Control Center».",
        "inst_error": "No se pudo instalar PwrBox5 Control Center:\n{e}",
        "inst_ocupado": "no se puede sustituir el programa instalado (¿sigue abierto?)",
        "inst_menu_desc": "Abre el panel de la PwrBox5",
        "desinstalado": "PwrBox5 Control Center desinstalado",
    },
    "en": {
        "puerto_def": "Port {n}",
        "sw_desc": "12V output {n}",
        "sw_cur": "{nombre} current (A)", "sw_cur_desc": "Port {n} current",
        "sw_pc_desc": "Fixed 12 V output (always on)",
        "sw_total": "Total current (A)", "sw_total_desc": "Total current",
        "sw_vin": "Input voltage (V)", "sw_vin_desc": "Input voltage",
        "sw_aht": "Total amp-hours", "sw_aht_desc": "Accumulated Ah",
        "sw_tmp": "CPU temperature (°C)", "sw_tmp_desc": "Teensy temperature",
        "conectado": "Connected to {puerto} (firmware {fw})",
        "sin_conexion": "No connection with {puerto}: {error}",
        "no_teensy": "the Teensy was not found (is it plugged in over USB?)",
        "sin_all": "the firmware has no ALL? command (version 5.1.0 or later is needed)",
        "on": "{nombre}: on", "off": "{nombre}: off",
        "sin12": "No 12 V power", "con12": "12 V power present ({v:.2f} V)",
        "vin_baja": "Low voltage: {v:.2f} V (warning below {lim:.1f} V)",
        "nina_on": "N.I.N.A. connected", "nina_off": "N.I.N.A. disconnected",
        "auto_on": "{nombre}: auto power-on enabled",
        "auto_off": "{nombre}: auto power-on disabled",
        "reset": "Counters reset (run time and amp-hours)",
        "ajustes": "Settings saved",
        "pc_cero": "Fixed output: zero calibrated ({off:.3f} A offset)",
        "pc_cero_off": "Fixed output: zero correction removed",
        "pc_cero_alto": "the channel reads {off:.2f} A: is the PC on? Zero it with the fixed "
                        "output carrying no load",
        "sin_caja": "no connection with the box",
        "inicio_on": "Start with Windows enabled", "inicio_off": "Start with Windows disabled",
        "inicio_solo_win": "start with Windows can only be set up on Windows",
        "cerrando": "Program closed from the panel",
        "ya_abierto": "The PwrBox5 driver is already running (it answers on port {port}).",
        "ya_abierto2": "Use that window, or open the panel: http://localhost:{port}/",
        "puerto_ocupado": "ERROR: port {port} is already in use.",
        "intro": "Press Enter to exit...",
        "panel": "Panel:  http://localhost:{port}/   (Teensy: {puerto})",
        "movil": "From a phone or tablet (same network): http://{ip}:{port}/",
        "nina_ayuda": "N.I.N.A.: Equipment > Switch > PwrBox5 (Alpaca).  Ctrl+C to exit.",
        "sin_panel": "pwrbox5_panel.html not found: put it in the same folder as the program.",
        "inst_ok": "PwrBox5 Control Center is installed and running in the background.\n\n"
                   "It will start with Windows. In N.I.N.A. you'll find it under "
                   "Equipment > Switch > PwrBox5 (Alpaca).\n\n"
                   "The web panel, if you want it, is in the Start menu: “PwrBox5 Control Center”.",
        "inst_error": "PwrBox5 Control Center could not be installed:\n{e}",
        "inst_ocupado": "the installed program can't be replaced (is it still open?)",
        "inst_menu_desc": "Opens the PwrBox5 panel",
        "desinstalado": "PwrBox5 Control Center uninstalled",
    },
}
_CFG = {"idioma": "es"}


def tr(clave, **kw):
    t = TEXTOS.get(_CFG.get("idioma", "es"), TEXTOS["es"])
    return t.get(clave, TEXTOS["es"][clave]).format(**kw)


def nombre_puerto(cfg, i):
    """Nombre de la salida i; los nombres por defecto se traducen."""
    n = cfg["port_names"][i]
    if re.fullmatch(r"(Puerto|Port) [1-8]", n):
        return tr("puerto_def", n=i + 1)
    return n


def buscar_teensy():
    """Puerto COM del Teensy (USB Serial de Teensyduino) o None."""
    try:
        from serial.tools import list_ports
    except ImportError:
        return None
    for p in list_ports.comports():
        if p.vid == TEENSY_VID and p.pid == TEENSY_PID:
            return p.device
    return None


def listar_puertos():
    try:
        from serial.tools import list_ports
        return [{"puerto": p.device, "descripcion": p.description,
                 "teensy": p.vid == TEENSY_VID and p.pid == TEENSY_PID} for p in list_ports.comports()]
    except Exception:
        return []


# --------------------------------------------------------------------------
# Arranque con Windows (acceso directo en la carpeta Inicio)
# --------------------------------------------------------------------------
EXE_NAME = "PwrBox5ControlCenter.exe"
INSTALL_DIR = os.path.join(os.environ.get("LOCALAPPDATA", BASE_DIR), "Programs", "PwrBox5")
INSTALLED_EXE = os.path.join(INSTALL_DIR, EXE_NAME)


def _carpeta_menu(*partes):
    return os.path.join(os.environ.get("APPDATA", ""), r"Microsoft\Windows\Start Menu\Programs", *partes)


def _ruta_acceso():
    return _carpeta_menu("Startup", "PwrBox5 Control Center.lnk")


def _ruta_menu():
    return _carpeta_menu("PwrBox5 Control Center.lnk")


def _destino_programa():
    """Ejecutable y argumentos base para lanzar este programa."""
    if FROZEN:
        return sys.executable, ""
    py = sys.executable
    pyw = os.path.join(os.path.dirname(py), "pythonw.exe")
    return (pyw if os.path.exists(pyw) else py), f'"{os.path.abspath(__file__)}"'


def crear_acceso(lnk, destino, args, descripcion=APP_NAME):
    q = lambda x: x.replace("'", "''")
    os.makedirs(os.path.dirname(lnk), exist_ok=True)
    ps = (f"$s=(New-Object -ComObject WScript.Shell).CreateShortcut('{q(lnk)}');"
          f"$s.TargetPath='{q(destino)}';$s.Arguments='{q(args)}';"
          f"$s.WorkingDirectory='{q(os.path.dirname(destino) if FROZEN else BASE_DIR)}';"
          f"$s.Description='{q(descripcion)}';$s.Save()")
    subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps],
                   check=True, capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def inicio_activado():
    return os.name == "nt" and os.path.exists(_ruta_acceso())


def poner_inicio(activar):
    if os.name != "nt":
        raise ValueError(tr("inicio_solo_win"))
    lnk = _ruta_acceso()
    if not activar:
        if os.path.exists(lnk):
            os.remove(lnk)
        return
    destino, base = _destino_programa()
    crear_acceso(lnk, destino, (base + " --inicio").strip())


def mensaje(texto, error=False):
    """Ventana de aviso de Windows (en el .exe no hay consola)."""
    print(texto)
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(0, texto, APP_NAME, 0x10 if error else 0x40)
        except Exception:
            pass


def esta_instalado_aqui():
    try:
        return FROZEN and os.path.normcase(os.path.abspath(sys.executable)) == os.path.normcase(INSTALLED_EXE)
    except Exception:
        return False


def instalar(http_port):
    """Primer doble clic al .exe descargado: se copia a su carpeta, crea los
    accesos (inicio con Windows y menú Inicio) y se queda en marcha en segundo
    plano."""
    import shutil
    # Si hay una versión anterior en marcha, se cierra para poder sustituirla.
    if otra_copia_abierta(http_port):
        try:
            import urllib.request
            urllib.request.urlopen(urllib.request.Request(
                f"http://127.0.0.1:{http_port}/pwr/salir", data=b"{}", method="POST",
                headers={"Content-Type": "application/json"}), timeout=3).read()
        except Exception:
            pass
        for _ in range(20):
            time.sleep(0.5)
            if not otra_copia_abierta(http_port):
                break
        time.sleep(1.0)
    os.makedirs(INSTALL_DIR, exist_ok=True)
    for intento in range(10):
        try:
            shutil.copy2(sys.executable, INSTALLED_EXE)
            break
        except PermissionError:
            time.sleep(1.0)
    else:
        raise IOError(tr("inst_ocupado"))
    # Conserva la configuración si había una junto al .exe descargado.
    cfg_origen = os.path.join(BASE_DIR, "pwrbox5_config.json")
    cfg_destino = os.path.join(INSTALL_DIR, "pwrbox5_config.json")
    if os.path.exists(cfg_origen) and not os.path.exists(cfg_destino):
        shutil.copy2(cfg_origen, cfg_destino)
    crear_acceso(_ruta_acceso(), INSTALLED_EXE, "--inicio")
    crear_acceso(_ruta_menu(), INSTALLED_EXE, "--panel", tr("inst_menu_desc"))
    subprocess.Popen([INSTALLED_EXE, "--inicio"], cwd=INSTALL_DIR, close_fds=True,
                     creationflags=getattr(subprocess, "DETACHED_PROCESS", 0)
                     | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))


def desinstalar():
    """Quita los accesos y borra la carpeta del programa al cerrarse."""
    for lnk in (_ruta_acceso(), _ruta_menu()):
        try:
            if os.path.exists(lnk):
                os.remove(lnk)
        except OSError:
            pass
    if esta_instalado_aqui():
        subprocess.Popen(f'cmd /c ping -n 4 127.0.0.1 >nul & rmdir /s /q "{INSTALL_DIR}"',
                         shell=True, close_fds=True,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
                         | getattr(subprocess, "DETACHED_PROCESS", 0))


# --------------------------------------------------------------------------
# Comunicación con el Teensy
# --------------------------------------------------------------------------
class PwrBox:
    def __init__(self, port):
        self.port_cfg = port            # "auto" o "COMx"
        self.port_name = port           # el que está en uso (se resuelve al conectar)
        self.ser = None
        self.lock = threading.Lock()
        self.has_all = None
        self._snap = None
        self._snap_t = 0.0
        self.pc_offset = 0.0        # A que se restan al canal 8
        self.pc_raw = None          # última lectura sin corregir del canal 8

    def connect(self):
        with self.lock:
            if self.ser and self.ser.is_open:
                return
            port = self.port_cfg
            if str(port).lower() == "auto":
                port = buscar_teensy()
                if not port:
                    self.port_name = "auto"
                    raise IOError(tr("no_teensy"))
            self.port_name = port
            # El baudrate lo ignora el USB del Teensy, pero hay que pasar alguno
            self.ser = serial.Serial(port, 230400, timeout=1.0)
            time.sleep(0.5)
            self.ser.reset_input_buffer()

    def disconnect(self):
        with self.lock:
            if self.ser:
                self.ser.close()
            self.ser = None
            self.has_all = None
            self._snap = None

    @property
    def connected(self):
        return bool(self.ser and self.ser.is_open)

    def cmd(self, text):
        """Envía un comando y devuelve el valor tras 'OK:' (o '' si solo 'OK')."""
        with self.lock:
            if not self.connected:
                raise IOError("No conectado")
            self.ser.reset_input_buffer()
            self.ser.write((text + "\n").encode("ascii"))
            line = self.ser.readline().decode("ascii", "replace").strip()
        if not line:
            raise IOError(f"Sin respuesta a {text}")
        if line.startswith("ER"):
            raise IOError(f"{text} -> {line}")
        if line.startswith("OK"):
            return line[3:] if len(line) > 2 else ""
        raise IOError(f"Respuesta inesperada a {text}: {line}")

    # --- Lectura de todo en una sola consulta (firmware 5.1.0 o posterior) ---
    # ALL? -> OK:estado,opciones,c0..c8,vin,tmp,aht,cur
    ALL_TTL = 1.0

    def snapshot(self):
        """Devuelve la lista de valores de ALL? (cacheada ALL_TTL s) o None si
        el firmware no tiene ese comando."""
        if self.has_all is False:
            return None
        now = time.monotonic()
        if self._snap and now - self._snap_t < self.ALL_TTL:
            return self._snap
        try:
            vals = [float(x) for x in self.cmd("ALL?").split(",")]
        except IOError as e:
            if "ER:" in str(e):
                self.has_all = False      # firmware antiguo: consultas sueltas
                return None
            raise
        if len(vals) != 15:
            self.has_all = False
            return None
        self.has_all = True
        # Canal 8: salida fija de 12 V (U10, siempre encendida; en el original
        # alimentaba el convertidor del Raspberry Pi). Se le resta el desfase de
        # cero calibrado con esa salida en vacío.
        self.pc_raw = vals[10]
        vals[10] = max(0.0, vals[10] - self.pc_offset)
        if vals[10] < 0.02:
            vals[10] = 0.0
        # Corriente total = 8 salidas + salida fija, ya corregida.
        vals[14] = sum(c for c in vals[2:11] if c >= 0.035)
        self._snap, self._snap_t = vals, now
        return vals

    def invalidate(self):
        self._snap = None

    def num(self, text):
        v = self.cmd(text).strip()
        # Por si el firmware devuelve 'canal:valor', nos quedamos con lo último
        last = v.split(":")[-1].strip().upper()
        if last in ("ON", "TRUE"):
            return 1.0
        if last in ("OFF", "FALSE"):
            return 0.0
        # Número, aunque venga con unidades (p. ej. '12.3V' o '0.45 A')
        m = re.search(r"[-+]?\d+(?:\.\d+)?", last) or re.search(r"[-+]?\d+(?:\.\d+)?", v)
        if not m:
            raise IOError(f"Respuesta no numérica a {text}: {v}")
        return float(m.group(0))


# --------------------------------------------------------------------------
# Servicio: lee la caja en segundo plano, guarda historial y sucesos
# --------------------------------------------------------------------------
class Monitor:
    def __init__(self, box, cfg):
        self.box = box
        self.cfg = cfg
        self.lock = threading.Lock()
        self.estado = None              # última lectura completa
        self.fw = None
        self.error = None
        self.hist = collections.deque(maxlen=int(HIST_HOURS * 3600 / HIST_STEP_S))
        self.eventos = collections.deque(maxlen=200)
        self.nina = False               # N.I.N.A. conectado por Alpaca
        self._last_hist = 0.0
        self._last_pah = 0.0
        self._pah = [0.0] * 8
        self.pc_ah = 0.0                # Ah de la salida fija (con desfase corregido)
        self._last_t = None
        self._prev_state = None
        self._vin_baja = False
        self._sin_12v = None

    def evento(self, texto, nivel="info"):
        with self.lock:
            self.eventos.append({"t": time.time(), "texto": texto, "nivel": nivel})
        print(time.strftime("%H:%M:%S"), texto)

    def nombre(self, i):
        return nombre_puerto(self.cfg, i)

    # --- bucle ---
    def run(self):
        while True:
            try:
                if not self.box.connected:
                    self.box.connect()
                    self.fw = self.box.cmd("VER?")
                    self.error = None
                    self.evento(tr("conectado", puerto=self.box.port_name, fw=self.fw))
                self._leer()
            except Exception as e:
                if self.error is None:
                    self.evento(tr("sin_conexion", puerto=self.box.port_name, error=e), "error")
                self.error = str(e)
                with self.lock:
                    self.estado = None
                self.box.disconnect()
                time.sleep(5)
                continue
            time.sleep(POLL_S)

    def _leer(self):
        snap = self.box.snapshot()
        if snap is None:
            raise IOError(tr("sin_all"))
        rnt = self.box.cmd("RNT?")
        try:
            h, m, sec = (int(x) for x in rnt.split(":"))
            runtime = h * 3600 + m * 60 + sec
        except ValueError:
            runtime = None
        now = time.time()
        if now - self._last_pah > 10:
            self._pah = [self.box.num(f"PAH?{i}") for i in range(8)]
            self._last_pah = now
        state, options = int(snap[0]), int(snap[1])
        vin = snap[11]
        pc = snap[10]
        if self._last_t is not None:
            self.pc_ah += pc * (now - self._last_t) / 3600.0
        self._last_t = now
        est = {
            "t": now, "state": state, "options": options,
            "corrientes": snap[2:10], "vin": vin, "tmp": snap[12],
            "aht": sum(self._pah) + self.pc_ah, "cur": snap[14], "runtime": runtime,
            "pah": list(self._pah), "pc": pc, "pc_raw": self.box.pc_raw,
        }
        with self.lock:
            self.estado = est
        self._sucesos(est)
        if now - self._last_hist >= HIST_STEP_S:
            self._last_hist = now
            with self.lock:
                self.hist.append([round(now, 1), round(vin, 2), round(snap[14], 3),
                                  round(snap[12], 1)] + [round(c, 3) for c in snap[2:10]]
                                 + [round(pc, 3)])

    def _sucesos(self, est):
        st = est["state"]
        if self._prev_state is not None and st != self._prev_state:
            for i in range(8):
                a, b = (self._prev_state >> i) & 1, (st >> i) & 1
                if a != b:
                    self.evento(tr("on" if b else "off", nombre=self.nombre(i)))
        self._prev_state = st
        vin = est["vin"]
        sin = vin < VIN_PRESENT
        if sin != self._sin_12v:
            if self._sin_12v is not None or sin:
                self.evento(tr("sin12") if sin else tr("con12", v=vin), "aviso" if sin else "info")
            self._sin_12v = sin
        lim = float(self.cfg.get("aviso_vin_min", 11.5))
        if not sin and vin < lim and not self._vin_baja:
            self._vin_baja = True
            self.evento(tr("vin_baja", v=vin, lim=lim), "aviso")
        elif self._vin_baja and (sin or vin > lim + 0.2):
            self._vin_baja = False

    # --- para el panel ---
    def resumen(self):
        with self.lock:
            est = dict(self.estado) if self.estado else None
            ev = list(self.eventos)[-60:]
        puertos = []
        for i in range(8):
            p = {"i": i, "nombre": self.nombre(i), "oculto": i in self.cfg.get("ocultos", [])}
            if est:
                p.update(on=bool((est["state"] >> i) & 1), auto=bool((est["options"] >> i) & 1),
                         a=est["corrientes"][i], ah=est["pah"][i])
            puertos.append(p)
        return {
            "idioma": self.cfg.get("idioma", "es"), "puerto_cfg": self.box.port_cfg,
            "inicio_windows": inicio_activado(), "es_windows": os.name == "nt",
            "abrir_navegador": self.cfg.get("abrir_navegador", False),
            "instalado": esta_instalado_aqui(),
            "conectado": est is not None, "puerto": self.box.port_name, "error": self.error,
            "fw": self.fw, "driver": DRIVER_VERSION, "nina": self.nina,
            "aviso_vin_min": self.cfg.get("aviso_vin_min", 11.5),
            "lect": None if not est else {k: est[k] for k in ("vin", "cur", "aht", "tmp", "runtime")},
            "puertos": puertos, "eventos": ev,
            "pc": {"nombre": self.cfg.get("pc_nombre", "PC"), "visible": self.cfg.get("pc_visible", True),
                   "offset": self.cfg.get("pc_offset_a", 0.0),
                   "a": est["pc"] if est else None, "ah": self.pc_ah if est else None,
                   "raw": est["pc_raw"] if est else None},
        }

    def historial(self, desde=0.0):
        with self.lock:
            return [p for p in self.hist if p[0] > desde]


# --------------------------------------------------------------------------
# Definición de los "switches" que verá N.I.N.A.
# --------------------------------------------------------------------------
def build_switches(cfg):
    sw = []
    for i in range(8):
        sw.append(dict(name=nombre_puerto(cfg, i), desc=tr("sw_desc", n=i + 1),
                       write=True, min=0, max=1, step=1, get=f"PWR?{i}", set=f"PWR#{i}:{{v}}",
                       bit=i))
    for i in range(8):
        sw.append(dict(name=tr("sw_cur", nombre=nombre_puerto(cfg, i)), desc=tr("sw_cur_desc", n=i + 1),
                       write=False, min=0, max=20, step=0.01, get=f"PWC?{i}", all=2 + i))
    sw.append(dict(name=tr("sw_cur", nombre=cfg.get("pc_nombre", "PC")), desc=tr("sw_pc_desc"),
                   write=False, min=0, max=20, step=0.01, get="PWC?8", all=10, pcfix=True))
    sw += [
        dict(name=tr("sw_total"), desc=tr("sw_total_desc"), write=False, min=0, max=40, step=0.01, get="CUR?", all=14),
        dict(name=tr("sw_vin"), desc=tr("sw_vin_desc"), write=False, min=0, max=20, step=0.01, get="VIN?", all=11),
        dict(name=tr("sw_aht"), desc=tr("sw_aht_desc"), write=False, min=0, max=10000, step=0.01, get="AHT?", all=13,
             mon="aht"),
        dict(name=tr("sw_tmp"), desc=tr("sw_tmp_desc"), write=False, min=-40, max=125, step=0.1, get="TMP?", all=12),
    ]
    return sw


# --------------------------------------------------------------------------
# Servidor Alpaca
# --------------------------------------------------------------------------
class AlpacaError(Exception):
    def __init__(self, num, msg):
        super().__init__(msg)
        self.num, self.msg = num, msg


NOT_CONNECTED, INVALID_VALUE, NOT_IMPL, DRIVER_ERR = 0x407, 0x401, 0x400, 0x500
server_tid = 0
tid_lock = threading.Lock()


def make_handler(box, switches, cfg, http_port, mon):
    def idx(p):
        try:
            i = int(p["id"])
        except (KeyError, ValueError):
            raise AlpacaError(INVALID_VALUE, "Id no válido")
        if not 0 <= i < len(switches):
            raise AlpacaError(INVALID_VALUE, "Id fuera de rango")
        return i

    def need_conn():
        if not mon.nina:
            raise AlpacaError(NOT_CONNECTED, "Dispositivo no conectado")
        if not box.connected:
            raise AlpacaError(DRIVER_ERR, f"{tr('sin_caja')} ({box.port_name})")

    def get_value(i):
        need_conn()
        s = switches[i]
        try:
            snap = box.snapshot()
            if s.get("mon") and mon.estado:
                return round(mon.estado[s["mon"]], 3)
            if snap is not None:
                if "bit" in s:
                    return float((int(snap[0]) >> s["bit"]) & 1)
                return snap[s["all"]]
            return box.num(s["get"])
        except Exception as e:
            raise AlpacaError(DRIVER_ERR, str(e))

    def set_value(i, v):
        need_conn()
        s = switches[i]
        if not s["write"]:
            raise AlpacaError(NOT_IMPL, "Switch de solo lectura")
        v = 1 if v >= 0.5 else 0
        try:
            box.cmd(s["set"].format(v=v))
            box.invalidate()
        except Exception as e:
            raise AlpacaError(DRIVER_ERR, str(e))

    def set_connected(val):
        # El puerto COM lo mantiene abierto el servicio; aquí solo se registra
        # si N.I.N.A. está conectado.
        if val and not box.connected:
            raise AlpacaError(DRIVER_ERR, f"{tr('sin_caja')} ({box.port_name}): {mon.error}")
        if val != mon.nina:
            mon.nina = val
            mon.evento(tr("nina_on") if val else tr("nina_off"))

    GET = {
        "connected": lambda p: mon.nina and box.connected,
        "connecting": lambda p: False,
        "name": lambda p: "PwrBox5",
        "description": lambda p: "PwrBox5 (Teensy LC) - David Allmon",
        "driverinfo": lambda p: "Driver Alpaca PwrBox5 por Roberto Ferrando",
        "driverversion": lambda p: DRIVER_VERSION,
        "interfaceversion": lambda p: 2,
        "supportedactions": lambda p: [],
        "devicestate": lambda p: [],
        "maxswitch": lambda p: len(switches),
        "canwrite": lambda p: switches[idx(p)]["write"],
        "canasync": lambda p: False,
        "statechangecomplete": lambda p: True,
        "getswitch": lambda p: get_value(idx(p)) >= 0.5,
        "getswitchvalue": lambda p: get_value(idx(p)),
        "getswitchname": lambda p: switches[idx(p)]["name"],
        "getswitchdescription": lambda p: switches[idx(p)]["desc"],
        "minswitchvalue": lambda p: switches[idx(p)]["min"],
        "maxswitchvalue": lambda p: switches[idx(p)]["max"],
        "switchstep": lambda p: switches[idx(p)]["step"],
    }

    def b(p, k):
        v = p.get(k, "").lower()
        if v not in ("true", "false"):
            raise AlpacaError(INVALID_VALUE, f"{k} debe ser True/False")
        return v == "true"

    def f(p, k):
        try:
            return float(p[k])
        except (KeyError, ValueError):
            raise AlpacaError(INVALID_VALUE, f"{k} no válido")

    def rename(i, name):
        cfg["port_names"][i] = name.strip()[:40] or tr("puerto_def", n=i + 1)
        switches[:] = build_switches(cfg)

    def save_cfg():
        with open(CONFIG_FILE, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh, ensure_ascii=False, indent=2)

    def setname(p):
        i = idx(p)
        if i >= 8:
            raise AlpacaError(NOT_IMPL, "Solo se pueden renombrar los puertos")
        rename(i, p.get("name", ""))
        save_cfg()

    PUT = {
        "connected": lambda p: set_connected(b(p, "connected")),
        "connect": lambda p: set_connected(True),
        "disconnect": lambda p: set_connected(False),
        "setswitch": lambda p: set_value(idx(p), 1.0 if b(p, "state") else 0.0),
        "setswitchvalue": lambda p: set_value(idx(p), f(p, "value")),
        "setswitchname": setname,
    }

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, obj, code=200):
            data = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _raw(self, body, ctype, code=200):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json_body(self):
            n = int(self.headers.get("Content-Length", 0) or 0)
            try:
                return json.loads(self.rfile.read(n).decode("utf-8") or "{}")
            except ValueError:
                return {}

        def _panel_api(self, path):
            """API JSON del panel web (rutas /pwr/...)."""
            try:
                if self.command == "GET" and path == "/pwr/estado":
                    return self._send(mon.resumen())
                if self.command == "GET" and path == "/pwr/puertos":
                    return self._send({"puertos": listar_puertos(), "detectado": buscar_teensy()})
                if self.command == "GET" and path == "/pwr/historial":
                    q = parse_qs(urlparse(self.path).query)
                    return self._send(mon.historial(float(q.get("desde", ["0"])[0])))
                if self.command != "POST":
                    return self._send({"error": "método no permitido"}, 405)
                d = self._json_body()
                if path in ("/pwr/puerto", "/pwr/auto"):
                    i = int(d["i"])
                    if not 0 <= i < 8:
                        raise ValueError("puerto fuera de rango")
                    on = 1 if d.get("on") else 0
                    cmd = "PWR" if path == "/pwr/puerto" else "PWA"
                    box.cmd(f"{cmd}#{i}:{on}")
                    box.invalidate()
                    if cmd == "PWA":
                        mon.evento(tr("auto_on" if on else "auto_off", nombre=mon.nombre(i)))
                    return self._send({"ok": True})
                if path == "/pwr/desinstalar":
                    mon.evento(tr("desinstalado"))
                    desinstalar()
                    self._send({"ok": True})
                    threading.Timer(0.5, lambda: os._exit(0)).start()
                    return
                if path == "/pwr/salir":
                    mon.evento(tr("cerrando"))
                    self._send({"ok": True})
                    threading.Timer(0.5, lambda: os._exit(0)).start()
                    return
                if path == "/pwr/pc_cero":
                    if d.get("borrar"):
                        off = 0.0
                    else:
                        if not box.connected:
                            raise IOError(tr("sin_caja"))
                        muestras = []
                        box.pc_offset = 0.0
                        for _ in range(5):
                            box.invalidate()
                            box.snapshot()
                            muestras.append(box.pc_raw)
                            time.sleep(0.6)
                        off = round(sum(muestras) / len(muestras), 3)
                        if off > 0.6:
                            box.pc_offset = cfg.get("pc_offset_a", 0.0)
                            raise ValueError(tr("pc_cero_alto", off=off))
                    cfg["pc_offset_a"] = off
                    box.pc_offset = off
                    box.invalidate()
                    save_cfg()
                    mon.evento(tr("pc_cero", off=off) if off else tr("pc_cero_off"))
                    return self._send({"ok": True, "offset": off})
                if path == "/pwr/reset":
                    box.cmd("CLR#")
                    box.invalidate()
                    mon._last_pah = 0
                    mon.pc_ah = 0.0
                    mon.evento(tr("reset"))
                    return self._send({"ok": True})
                if path == "/pwr/ajustes":
                    for i, n in enumerate(d.get("nombres", [])[:8]):
                        rename(i, str(n))
                    if "ocultos" in d:
                        cfg["ocultos"] = sorted({int(x) for x in d["ocultos"] if 0 <= int(x) < 8})
                    if d.get("idioma") in ("es", "en"):
                        cfg["idioma"] = d["idioma"]
                    if "pc_nombre" in d:
                        cfg["pc_nombre"] = str(d["pc_nombre"]).strip()[:40] or "PC"
                    if "abrir_navegador" in d:
                        cfg["abrir_navegador"] = bool(d["abrir_navegador"])
                    if "puerto" in d:
                        nuevo = str(d["puerto"]).strip() or "auto"
                        if nuevo != box.port_cfg:
                            cfg["puerto"] = box.port_cfg = nuevo
                            box.disconnect()            # el servicio reconecta con el nuevo
                    if "inicio_windows" in d and bool(d["inicio_windows"]) != inicio_activado():
                        poner_inicio(bool(d["inicio_windows"]))
                        mon.evento(tr("inicio_on") if d["inicio_windows"] else tr("inicio_off"))
                    switches[:] = build_switches(cfg)
                    if "pc_visible" in d:
                        cfg["pc_visible"] = bool(d["pc_visible"])
                    if "aviso_vin_min" in d:
                        cfg["aviso_vin_min"] = max(0.0, min(20.0, float(d["aviso_vin_min"])))
                    save_cfg()
                    mon.evento(tr("ajustes"))
                    return self._send({"ok": True})
                return self._send({"error": "no encontrado"}, 404)
            except (KeyError, TypeError) as e:
                return self._send({"error": f"datos no válidos: {e}"}, 400)
            except ValueError as e:
                return self._send({"error": str(e)}, 400)
            except Exception as e:
                return self._send({"error": str(e)}, 500)

        def _params(self):
            u = urlparse(self.path)
            q = parse_qs(u.query)
            if self.command in ("PUT", "POST"):
                n = int(self.headers.get("Content-Length", 0) or 0)
                q.update(parse_qs(self.rfile.read(n).decode("utf-8"), keep_blank_values=True))
            return u.path.lower().rstrip("/"), {k.lower(): v[0] for k, v in q.items()}

        def _handle(self, table):
            global server_tid
            path = urlparse(self.path).path.lower().rstrip("/")

            # --- Panel web ---
            if path.startswith("/pwr/"):
                return self._panel_api(path)
            if path in ("", "/panel", "/setup", "/setup/v1/switch/0/setup") and self.command == "GET":
                try:
                    with open(PANEL_FILE, "rb") as fh:
                        body = fh.read()
                except OSError:
                    body = f"<meta charset='utf-8'><p>{tr('sin_panel')}</p>".encode("utf-8")
                return self._raw(body, "text/html; charset=utf-8")

            path, p = self._params()

            # --- Management API ---
            if path == "/management/apiversions":
                return self._send({"Value": [1]})
            if path == "/management/v1/description":
                return self._send({"Value": {"ServerName": "PwrBox5 Alpaca", "Manufacturer": "Roberto Ferrando",
                                             "ManufacturerVersion": DRIVER_VERSION, "Location": "Observatorio"}})
            if path == "/management/v1/configureddevices":
                return self._send({"Value": [{"DeviceName": "PwrBox5", "DeviceType": "Switch", "DeviceNumber": 0,
                                              "UniqueID": "pwrbox5-rferrando-0001"}]})
            prefix = "/api/v1/switch/0/"
            if not path.startswith(prefix):
                return self._send({"error": "not found"}, 404)
            method = path[len(prefix):]

            with tid_lock:
                server_tid += 1
                stid = server_tid
            try:
                ctid = int(p.get("clienttransactionid", 0))
            except ValueError:
                ctid = 0
            resp = {"ClientTransactionID": ctid, "ServerTransactionID": stid, "ErrorNumber": 0, "ErrorMessage": ""}

            fn = table.get(method)
            if fn is None:
                resp.update(ErrorNumber=NOT_IMPL, ErrorMessage=f"{method} no implementado")
                return self._send(resp)
            try:
                val = fn(p)
                if self.command == "GET":
                    resp["Value"] = val
            except AlpacaError as e:
                resp.update(ErrorNumber=e.num, ErrorMessage=e.msg)
            except Exception as e:
                resp.update(ErrorNumber=DRIVER_ERR, ErrorMessage=str(e))
            self._send(resp)

        def do_GET(self):
            self._handle(GET)

        def do_PUT(self):
            self._handle(PUT)

        def do_POST(self):
            self._handle({})

    return Handler


class AlpacaHTTPServer(ThreadingHTTPServer):
    """Servidor HTTP del driver.

    En Windows no se activa SO_REUSEADDR: con él, dos copias del driver
    podrían escuchar a la vez en el mismo puerto. En Linux sí, para poder
    reiniciar enseguida. Además, main() comprueba antes si ya hay otra copia
    respondiendo."""
    allow_reuse_address = os.name != "nt"
    daemon_threads = True


def otra_copia_abierta(port):
    """True si ya hay un driver PwrBox5 respondiendo en ese puerto."""
    import urllib.request
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/management/v1/description", timeout=1.5) as r:
            return "PwrBox5" in r.read().decode("utf-8", "replace")
    except Exception:
        return False


def discovery_responder(http_port):
    """Responde a la búsqueda automática de dispositivos Alpaca (UDP 32227)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("", 32227))
    reply = json.dumps({"AlpacaPort": http_port}).encode()
    while True:
        data, addr = s.recvfrom(1024)
        if b"alpacadiscovery1" in data:
            s.sendto(reply, addr)


def ip_local():
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))     # no envía nada: solo elige la interfaz
            return s.getsockname()[0]
    except OSError:
        return None


def _sin_consola():
    """En el .exe sin ventana no hay consola: todo va al archivo de registro."""
    if sys.stdout is None or sys.stderr is None:
        f = open(LOG_FILE, "a", encoding="utf-8", buffering=1)
        sys.stdout = sys.stderr = f
        return True
    return False


def _esperar_intro(sin_consola):
    if sin_consola:
        return
    try:
        input(tr("intro"))
    except (EOFError, RuntimeError):
        pass


def main():
    sin_consola = _sin_consola()
    ap = argparse.ArgumentParser(description="PwrBox5 Control Center (ASCOM Alpaca Switch + panel web)")
    ap.add_argument("--port", default=None, help="Puerto COM del Teensy (p. ej. COM3). Por defecto, el de la "
                                                 "configuración o búsqueda automática")
    ap.add_argument("--http", type=int, default=11111, help="Puerto HTTP Alpaca y del panel (por defecto 11111)")
    ap.add_argument("--inicio", action="store_true", help="Arranque con Windows: en segundo plano, sin navegador")
    ap.add_argument("--panel", action="store_true", help="Abrir el panel en el navegador")
    ap.add_argument("--no-instalar", action="store_true", help="(.exe) usar sin instalar, desde donde esté")
    args = ap.parse_args()

    cfg = dict(DEFAULT_CONFIG)
    if os.path.exists(CONFIG_FILE):
        with open(CONFIG_FILE, encoding="utf-8") as fh:
            cfg.update(json.load(fh))
    else:
        with open(CONFIG_FILE, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh, ensure_ascii=False, indent=2)
    _CFG.clear()
    _CFG.update(cfg)            # tr() lee el idioma de aquí

    url = f"http://localhost:{args.http}/"
    # .exe descargado (no instalado): se instala solo y se queda en marcha.
    if FROZEN and os.name == "nt" and not esta_instalado_aqui() and not args.no_instalar:
        try:
            instalar(args.http)
            mensaje(tr("inst_ok"))
        except Exception as e:
            mensaje(tr("inst_error", e=e), error=True)
        return
    if otra_copia_abierta(args.http):
        # Ya está en marcha (p. ej. arrancó con Windows): solo se abre el panel
        # si se ha pedido (acceso del menú Inicio) o si se arranca a mano.
        if args.panel or not args.inicio:
            webbrowser.open(url)
        print(tr("ya_abierto", port=args.http))
        print(tr("ya_abierto2", port=args.http))
        _esperar_intro(sin_consola or args.inicio or args.panel)
        return

    box = PwrBox(args.port or cfg.get("puerto", "auto"))     # --port solo vale para esta sesión
    names = list(cfg.get("port_names", []))
    cfg["port_names"] = (names + DEFAULT_CONFIG["port_names"])[:8]
    switches = build_switches(cfg)
    box.pc_offset = float(cfg.get("pc_offset_a", 0.0))
    mon = Monitor(box, cfg)
    # La configuración se comparte con tr(): al cambiar el idioma en el panel
    # cambian también los textos del driver.
    globals()["_CFG"] = cfg

    try:
        srv = AlpacaHTTPServer(("0.0.0.0", args.http), make_handler(box, switches, cfg, args.http, mon))
    except OSError:
        print(tr("puerto_ocupado", port=args.http))
        _esperar_intro(sin_consola)
        return
    threading.Thread(target=discovery_responder, args=(args.http,), daemon=True).start()
    threading.Thread(target=mon.run, daemon=True).start()
    print(f"{APP_NAME} {DRIVER_VERSION} · Roberto Ferrando")
    print(tr("panel", port=args.http, puerto=box.port_cfg))
    ip = ip_local()
    if ip:
        print(tr("movil", ip=ip, port=args.http))
    print(tr("nina_ayuda"))
    if args.panel or (cfg.get("abrir_navegador", False) and not args.inicio):
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        box.disconnect()


if __name__ == "__main__":
    main()
