#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
PwrBox5 -> ASCOM Alpaca Switch driver para Windows / N.I.N.A.
Autor del puerto: Roberto Ferrando
Hardware y firmware originales: David Allmon (davidallmon.com, PwrBox5)

Habla con el Teensy LC por el puerto serie USB (protocolo de texto del
firmware powerctl_teensy.ino v5) y expone un dispositivo "Switch" Alpaca
que N.I.N.A. descubre automáticamente.

Requisitos: Python 3.8+ y pyserial  (pip install pyserial)
Uso:        python pwrbox5_alpaca.py --port COM5
"""
import argparse
import html
import json
import os
import re
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

import serial  # pyserial

DRIVER_VERSION = "1.2.0"
CONFIG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "pwrbox5_config.json")
DEFAULT_CONFIG = {
    "port_names": [f"Puerto {i + 1}" for i in range(8)],
}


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
    # Potencia (W = tensión de entrada x corriente), calculada en el driver
    for i in range(8):
        sw.append(dict(name=f"Potencia {cfg['port_names'][i]} (W)", desc=f"Potencia puerto {i + 1}",
                       write=False, min=0, max=300, step=0.1, watt=i))
    sw += [
        dict(name="Corriente total (A)", desc="Corriente total", write=False, min=0, max=40, step=0.01, get="CUR?", all=14),
        dict(name="Potencia total (W)", desc="Potencia total", write=False, min=0, max=600, step=0.1, watt="total"),
        dict(name="Tensión entrada (V)", desc="Tensión de entrada", write=False, min=0, max=20, step=0.01, get="VIN?", all=11),
        dict(name="Amperios-hora total", desc="Ah acumulados", write=False, min=0, max=10000, step=0.01, get="AHT?", all=13),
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


def make_handler(box, switches, cfg, http_port):
    def idx(p):
        try:
            i = int(p["id"])
        except (KeyError, ValueError):
            raise AlpacaError(INVALID_VALUE, "Id no válido")
        if not 0 <= i < len(switches):
            raise AlpacaError(INVALID_VALUE, "Id fuera de rango")
        return i

    def need_conn():
        if not box.connected:
            raise AlpacaError(NOT_CONNECTED, "Dispositivo no conectado")

    def get_value(i):
        need_conn()
        s = switches[i]
        try:
            snap = box.snapshot()
            if "watt" in s:
                w = s["watt"]
                if snap is not None:
                    vin = snap[11]
                    amps = snap[14] if w == "total" else snap[2 + w]
                else:
                    vin = box.num("VIN?")
                    amps = box.num("CUR?" if w == "total" else f"PWC?{w}")
                return round(vin * amps, 1)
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
        if val:
            try:
                box.connect()
            except Exception as e:
                raise AlpacaError(DRIVER_ERR, f"No se pudo abrir {box.port_name}: {e}")
        else:
            box.disconnect()

    GET = {
        "connected": lambda p: box.connected,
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
        switches[16 + i]["name"] = f"Potencia {name} (W)"

    def save_cfg():
        with open(CONFIG_FILE, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh, ensure_ascii=False, indent=2)

    def setname(p):
        i = idx(p)
        if i >= 8:
            raise AlpacaError(NOT_IMPL, "Solo se pueden renombrar los puertos")
        rename(i, p.get("name", ""))
        save_cfg()

    def setup_page(msg=""):
        rows = "".join(
            f"<tr><td>Puerto {i + 1}</td><td><input name='p{i}' maxlength='40' "
            f"value='{html.escape(cfg['port_names'][i], quote=True)}'></td></tr>" for i in range(8))
        return (f"""<html><head><meta charset='utf-8'><title>PwrBox5</title>
<style>body{{font-family:Segoe UI,Arial;background:#1e2a33;color:#ddd;padding:20px}}
input{{background:#2b3a45;color:#fff;border:1px solid #567;padding:6px;width:260px}}
td{{padding:4px 10px}} button{{background:#2a8a6a;color:#fff;border:0;padding:8px 20px;margin-top:12px;cursor:pointer}}
.ok{{color:#6f6}}</style></head><body>
<h2>PwrBox5 Alpaca</h2>
<p>Puerto serie: {html.escape(box.port_name)} &middot; conectado: {'sí' if box.connected else 'no'}</p>
<h3>Nombres de los puertos</h3>
<form method='post'><table>{rows}</table><button type='submit'>Guardar</button></form>
<p class='ok'>{msg}</p>
<p>Tras guardar, en N.I.N.A. desconecta y vuelve a conectar el Switch para ver los nombres nuevos.</p>
<p style='color:#789;font-size:12px'>Driver {DRIVER_VERSION} &middot; Roberto Ferrando &middot; PwrBox5 de David Allmon</p>
</body></html>""").encode("utf-8")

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

        def _params(self):
            u = urlparse(self.path)
            q = parse_qs(u.query)
            if self.command in ("PUT", "POST"):
                n = int(self.headers.get("Content-Length", 0) or 0)
                q.update(parse_qs(self.rfile.read(n).decode("utf-8"), keep_blank_values=True))
            return u.path.lower().rstrip("/"), {k.lower(): v[0] for k, v in q.items()}

        def _handle(self, table):
            global server_tid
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
            if path in ("", "/", "/setup", "/setup/v1/switch/0/setup"):
                msg = ""
                if self.command == "POST":
                    for i in range(8):
                        if f"p{i}" in p:
                            rename(i, p[f"p{i}"])
                    save_cfg()
                    msg = "Nombres guardados."
                body = setup_page(msg)
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                return self.wfile.write(body)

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
    """Servidor HTTP que no permite dos copias del driver en el mismo puerto.

    En Windows, SO_REUSEADDR deja que dos procesos escuchen a la vez en el
    mismo puerto, y solo uno de ellos tendría el puerto COM abierto."""
    allow_reuse_address = False
    daemon_threads = True

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):      # solo existe en Windows
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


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

    try:
        srv = AlpacaHTTPServer(("0.0.0.0", args.http), make_handler(box, switches, cfg, args.http))
    except OSError:
        print(f"ERROR: el puerto {args.http} ya está en uso.")
        print("Probablemente el driver PwrBox5 ya está abierto en otra ventana: ciérrala")
        print("o usa esa. (También puedes elegir otro puerto con --http)")
        input("Pulsa Intro para salir...")
        return
    threading.Thread(target=discovery_responder, args=(args.http,), daemon=True).start()
    print(f"PwrBox5 Alpaca escuchando en http://localhost:{args.http}  (Teensy en {args.port})")
    print("Ctrl+C para salir.")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        box.disconnect()


if __name__ == "__main__":
    main()
