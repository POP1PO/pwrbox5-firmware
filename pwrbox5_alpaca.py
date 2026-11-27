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
Uso:        python pwrbox5_alpaca.py --port COM5
"""
import argparse
import collections
import json
import os
import re
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

import serial  # pyserial

DRIVER_VERSION = "2.1.0"
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_FILE = os.path.join(BASE_DIR, "pwrbox5_config.json")
PANEL_FILE = os.path.join(BASE_DIR, "pwrbox5_panel.html")
DEFAULT_CONFIG = {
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
# Comunicación con el Teensy
# --------------------------------------------------------------------------
class PwrBox:
    def __init__(self, port):
        self.port_name = port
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
            # El baudrate lo ignora el USB del Teensy, pero hay que pasar alguno
            self.ser = serial.Serial(self.port_name, 230400, timeout=1.0)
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
        return self.cfg["port_names"][i]

    # --- bucle ---
    def run(self):
        while True:
            try:
                if not self.box.connected:
                    self.box.connect()
                    self.fw = self.box.cmd("VER?")
                    self.error = None
                    self.evento(f"Conectado a {self.box.port_name} (firmware {self.fw})")
                self._leer()
            except Exception as e:
                if self.error is None:
                    self.evento(f"Sin conexión con {self.box.port_name}: {e}", "error")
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
            raise IOError("el firmware no tiene ALL? (hace falta la versión 5.1.0 o posterior)")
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
                    self.evento(f"{self.nombre(i)}: {'encendido' if b else 'apagado'}")
        self._prev_state = st
        vin = est["vin"]
        sin = vin < VIN_PRESENT
        if sin != self._sin_12v:
            if self._sin_12v is not None or sin:
                self.evento("Sin alimentación de 12 V" if sin else f"Alimentación de 12 V presente ({vin:.2f} V)",
                            "aviso" if sin else "info")
            self._sin_12v = sin
        lim = float(self.cfg.get("aviso_vin_min", 11.5))
        if not sin and vin < lim and not self._vin_baja:
            self._vin_baja = True
            self.evento(f"Tensión baja: {vin:.2f} V (aviso por debajo de {lim:.1f} V)", "aviso")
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
        sw.append(dict(name=cfg["port_names"][i], desc=f"Salida 12V {i + 1}",
                       write=True, min=0, max=1, step=1, get=f"PWR?{i}", set=f"PWR#{i}:{{v}}",
                       bit=i))
    for i in range(8):
        sw.append(dict(name=f"Corriente {cfg['port_names'][i]} (A)", desc=f"Corriente puerto {i + 1}",
                       write=False, min=0, max=20, step=0.01, get=f"PWC?{i}", all=2 + i))
    sw.append(dict(name=f"Corriente {cfg.get('pc_nombre', 'PC')} (A)", desc="Salida fija de 12 V (siempre encendida)",
                   write=False, min=0, max=20, step=0.01, get="PWC?8", all=10, pcfix=True))
    sw += [
        dict(name="Corriente total (A)", desc="Corriente total", write=False, min=0, max=40, step=0.01, get="CUR?", all=14),
        dict(name="Tensión entrada (V)", desc="Tensión de entrada", write=False, min=0, max=20, step=0.01, get="VIN?", all=11),
        dict(name="Amperios-hora total", desc="Ah acumulados", write=False, min=0, max=10000, step=0.01, get="AHT?", all=13,
             mon="aht"),
        dict(name="Temperatura CPU (°C)", desc="Temperatura del Teensy", write=False, min=-40, max=125, step=0.1, get="TMP?", all=12),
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
            raise AlpacaError(DRIVER_ERR, f"Sin conexión con la caja en {box.port_name}")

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
            raise AlpacaError(DRIVER_ERR, f"Sin conexión con la caja en {box.port_name}: {mon.error}")
        if val != mon.nina:
            mon.nina = val
            mon.evento("N.I.N.A. conectado" if val else "N.I.N.A. desconectado")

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
        name = name.strip()[:40] or f"Puerto {i + 1}"
        cfg["port_names"][i] = name
        switches[i]["name"] = name
        switches[i]["desc"] = f"Salida 12V {i + 1}"
        switches[8 + i]["name"] = f"Corriente {name} (A)"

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
                        mon.evento(f"{mon.nombre(i)}: arranque automático {'activado' if on else 'desactivado'}")
                    return self._send({"ok": True})
                if path == "/pwr/pc_cero":
                    if d.get("borrar"):
                        off = 0.0
                    else:
                        if not box.connected:
                            raise IOError("sin conexión con la caja")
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
                            raise ValueError(f"el canal marca {off:.2f} A: ¿está el PC encendido? "
                                             "Hay que poner a cero con la salida fija sin consumo")
                    cfg["pc_offset_a"] = off
                    box.pc_offset = off
                    box.invalidate()
                    save_cfg()
                    mon.evento(f"Salida fija: cero calibrado ({off:.3f} A de desfase)" if off
                               else "Salida fija: corrección de cero quitada")
                    return self._send({"ok": True, "offset": off})
                if path == "/pwr/reset":
                    box.cmd("CLR#")
                    box.invalidate()
                    mon._last_pah = 0
                    mon.pc_ah = 0.0
                    mon.evento("Contadores puestos a cero (tiempo y amperios-hora)")
                    return self._send({"ok": True})
                if path == "/pwr/ajustes":
                    for i, n in enumerate(d.get("nombres", [])[:8]):
                        rename(i, str(n))
                    if "ocultos" in d:
                        cfg["ocultos"] = sorted({int(x) for x in d["ocultos"] if 0 <= int(x) < 8})
                    if "pc_nombre" in d:
                        n = str(d["pc_nombre"]).strip()[:40] or "PC"
                        cfg["pc_nombre"] = n
                        for sw_ in switches:
                            if sw_.get("pcfix"):
                                sw_["name"] = f"Corriente {n} (A)"
                    if "pc_visible" in d:
                        cfg["pc_visible"] = bool(d["pc_visible"])
                    if "aviso_vin_min" in d:
                        cfg["aviso_vin_min"] = max(0.0, min(20.0, float(d["aviso_vin_min"])))
                    save_cfg()
                    mon.evento("Ajustes guardados")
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
                    body = ("<meta charset='utf-8'><p>No encuentro pwrbox5_panel.html: ponlo en la "
                            "misma carpeta que pwrbox5_alpaca.py.</p>").encode("utf-8")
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


def main():
    ap = argparse.ArgumentParser(description="Driver ASCOM Alpaca para PwrBox5")
    ap.add_argument("--port", required=True, help="Puerto COM del Teensy, p. ej. COM5")
    ap.add_argument("--http", type=int, default=11111, help="Puerto HTTP Alpaca (por defecto 11111)")
    args = ap.parse_args()

    cfg = dict(DEFAULT_CONFIG)
    if os.path.exists(CONFIG_FILE):
        with open(CONFIG_FILE, encoding="utf-8") as fh:
            cfg.update(json.load(fh))
    else:
        with open(CONFIG_FILE, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh, ensure_ascii=False, indent=2)

    box = PwrBox(args.port)
    names = list(cfg.get("port_names", []))
    cfg["port_names"] = (names + DEFAULT_CONFIG["port_names"])[:8]
    switches = build_switches(cfg)
    box.pc_offset = float(cfg.get("pc_offset_a", 0.0))
    mon = Monitor(box, cfg)

    if otra_copia_abierta(args.http):
        print(f"El driver PwrBox5 ya está abierto (responde en el puerto {args.http}).")
        print(f"Usa esa ventana, o abre el panel: http://localhost:{args.http}/")
        try:
            input("Pulsa Intro para salir...")
        except EOFError:
            pass
        return
    try:
        srv = AlpacaHTTPServer(("0.0.0.0", args.http), make_handler(box, switches, cfg, args.http, mon))
    except OSError:
        print(f"ERROR: el puerto {args.http} ya está en uso.")
        print("Probablemente el driver PwrBox5 ya está abierto en otra ventana: ciérrala")
        print("o usa esa. (También puedes elegir otro puerto con --http)")
        try:
            input("Pulsa Intro para salir...")
        except EOFError:
            pass
        return
    threading.Thread(target=discovery_responder, args=(args.http,), daemon=True).start()
    threading.Thread(target=mon.run, daemon=True).start()
    print(f"PwrBox5 Control Center {DRIVER_VERSION} · Roberto Ferrando")
    print(f"Panel:  http://localhost:{args.http}/   (Teensy en {args.port})")
    ip = ip_local()
    if ip:
        print(f"Desde el móvil o la tablet (misma red): http://{ip}:{args.http}/")
    print("N.I.N.A.: Equipo > Interruptor > PwrBox5 (Alpaca).  Ctrl+C para salir.")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        box.disconnect()


if __name__ == "__main__":
    main()
