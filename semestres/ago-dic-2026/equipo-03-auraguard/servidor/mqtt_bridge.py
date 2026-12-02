# ============================================
# Proyecto:  AuraGuard - Sistema de Seguridad Transportable
# Archivo:   mqtt_bridge.py
# Objetivo:  Servidor de IA sin retraso de frames, doble confirmacion facial, registro web y Firebase.
# Equipo:    Equipo 03 - Andre (23240369), Victor (23240496)
# ============================================

import base64
import json
import os
import queue
import re
import shutil
import sys
import threading
import time
from collections import deque
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

import cv2
import numpy as np
import paho.mqtt.client as mqtt

import config
from firebase_logger import FirebaseLogger
from ia.detector import Detector

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

BASE = os.path.dirname(os.path.abspath(__file__))
DIR_MODELOS = os.path.join(BASE, "modelos")
DIR_AUTORIZADOS = os.path.join(BASE, "autorizados")
DIR_CAPTURAS = os.path.join(BASE, "capturas")
DIR_LOGS = os.path.join(BASE, "logs")
RUTA_META = os.path.join(DIR_AUTORIZADOS, "usuarios_meta.json")
RUTA_WEB = os.path.abspath(os.path.join(BASE, "..", "web", "index.html"))

T_FRAME = "auraguard/cam/frame"
T_PIR = "auraguard/sensores/pir"
T_DIST = "auraguard/sensores/distancia"
T_SISTEMA = "auraguard/estado/sistema"
T_ESP32 = "auraguard/estado/esp32"
T_CAM_ESTADO = "auraguard/estado/cam"
T_ESTADO_ALARMA = "auraguard/actuadores/alarma/estado"
T_CMD_ALARMA = "auraguard/actuadores/alarma/cmd"
T_CMD_SERVO = "auraguard/actuadores/servo/cmd"
T_CMD_SISTEMA = "auraguard/sistema/cmd"
T_DECISION = "auraguard/ia/decision"

UMBRAL_DIST = getattr(config, "UMBRAL_DISTANCIA_CM", 30)
PAUSA_AUTORIZADO_S = 30.0
TOTAL_MUESTRAS_REGISTRO = 15
PUERTO_API_WEB = 5050

frames = queue.Queue(maxsize=1)
ctx = {"pir": 0, "dist": None, "armado": True, "alarma": "OFF", "trigger": None, "esp32": "?", "cam": "?"}
fb = None
mqtt_cliente_global = None
detector_global = None
ultima_lectura_fb = 0.0
rearmar_en = None

lock_web = threading.Lock()
ultimo_jpeg_web = None
reg_estado = {
    "activo": False,
    "nombre": "",
    "rol": "",
    "identificador": "",
    "capturadas": 0,
    "total": TOTAL_MUESTRAS_REGISTRO,
    "mensaje": "Listo para registrar",
    "completado": False,
    "error": None,
}


def log(msg):
    linea = "[%s] %s" % (datetime.now().strftime("%H:%M:%S"), msg)
    print(linea, flush=True)
    try:
        with open(os.path.join(DIR_LOGS, "decisiones.log"), "a", encoding="utf-8") as f:
            f.write(datetime.now().strftime("%Y-%m-%d ") + linea + "\n")
    except OSError:
        pass


def leer_meta_usuarios():
    if os.path.isfile(RUTA_META):
        try:
            with open(RUTA_META, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}


def guardar_meta_usuarios(meta):
    os.makedirs(DIR_AUTORIZADOS, exist_ok=True)
    with open(RUTA_META, "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)


def obtener_usuarios_registrados():
    meta = leer_meta_usuarios()
    usuarios = []
    if os.path.isdir(DIR_AUTORIZADOS):
        for nombre in sorted(os.listdir(DIR_AUTORIZADOS)):
            ruta = os.path.join(DIR_AUTORIZADOS, nombre)
            if os.path.isdir(ruta):
                fotos = [f for f in os.listdir(ruta) if f.lower().endswith((".jpg", ".jpeg", ".png"))]
                if fotos:
                    info = meta.get(nombre, {})
                    usuarios.append({
                        "nombre": nombre,
                        "rol": info.get("rol", "Familiar"),
                        "identificador": info.get("identificador", "—"),
                        "fecha_registro": info.get("fecha_registro", "—"),
                        "muestras": len(fotos),
                    })
    return usuarios


def construir_estado_actual():
    restante = max(0, int(rearmar_en - time.time())) if (not ctx["armado"] and rearmar_en is not None) else 0
    if ctx["armado"]:
        etiqueta = "ARMADO"
    elif restante > 0:
        etiqueta = f"DESARMADO ({restante}s)"
    else:
        etiqueta = "DESARMADO"
    return {
        "armado": ctx["armado"],
        "estado_sistema": etiqueta,
        "alarma": ctx["alarma"],
        "distancia_cm": ctx["dist"],
        "pir": ctx["pir"],
        "esp32": ctx["esp32"],
        "cam": ctx["cam"],
    }


def sincronizar_usuarios_firebase():
    if fb:
        fb.actualizar_estado({
            "usuarios_autorizados": obtener_usuarios_registrados(),
            "actualizado": datetime.now().isoformat(timespec="seconds"),
        })


def limpiar_nombre(texto):
    limpio = re.sub(r"[^a-zA-Z0-9áéíóúÁÉÍÓÚñÑ _-]", "", texto).strip()
    return re.sub(r"\s+", " ", limpio)


def frame_a_base64(img, calidad=65):
    ok, buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), calidad])
    if not ok:
        return None
    return "data:image/jpeg;base64," + base64.b64encode(buf.tobytes()).decode("ascii")


def actualizar_preview_web(img):
    global ultimo_jpeg_web
    ok, buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), 75])
    if ok:
        with lock_web:
            ultimo_jpeg_web = buf.tobytes()


class ManejadorWebAPI(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def _enviar_cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")

    def _enviar_json(self, codigo, payload):
        cuerpo = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(codigo)
        self._enviar_cors()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(cuerpo)))
        self.end_headers()
        self.wfile.write(cuerpo)

    def do_OPTIONS(self):
        self.send_response(204)
        self._enviar_cors()
        self.end_headers()

    def do_GET(self):
        ruta = urlparse(self.path).path
        if ruta == "/" or ruta == "/index.html":
            if os.path.isfile(RUTA_WEB):
                with open(RUTA_WEB, "rb") as f:
                    html = f.read()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html)))
                self.end_headers()
                self.wfile.write(html)
            else:
                self._enviar_json(404, {"error": "No se encontro web/index.html"})
        elif ruta == "/api/frame":
            with lock_web:
                datos = ultimo_jpeg_web
            if datos:
                self.send_response(200)
                self._enviar_cors()
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(datos)))
                self.end_headers()
                self.wfile.write(datos)
            else:
                self.send_response(204)
                self._enviar_cors()
                self.end_headers()
        elif ruta == "/api/registro/estado":
            with lock_web:
                estado_copia = dict(reg_estado)
            self._enviar_json(200, {
                "registro": estado_copia,
                "usuarios": obtener_usuarios_registrados(),
                "cam_estado": ctx["cam"],
                "estado_actual": construir_estado_actual(),
            })
        else:
            self._enviar_json(404, {"error": "Ruta no encontrada"})

    def do_POST(self):
        global rearmar_en
        ruta = urlparse(self.path).path
        largo = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(largo) if largo > 0 else b"{}"
        try:
            body = json.loads(raw.decode("utf-8"))
        except Exception:
            body = {}

        if ruta == "/api/sistema/estado":
            nuevo_armado = bool(body.get("armado", True))
            ctx["armado"] = nuevo_armado
            rearmar_en = None
            ctx["trigger"] = None
            estado_txt = "ARMADO" if nuevo_armado else "DESARMADO"

            if mqtt_cliente_global is not None:
                mqtt_cliente_global.publish(T_CMD_SISTEMA, "ARMAR" if nuevo_armado else "DESARMAR")
                mqtt_cliente_global.publish(T_SISTEMA, estado_txt, retain=True)
                if not nuevo_armado:
                    mqtt_cliente_global.publish(T_CMD_ALARMA, "OFF")
                    mqtt_cliente_global.publish(T_CMD_SERVO, "SUBIR")

            if fb:
                fb.actualizar_estado({
                    "armado": nuevo_armado,
                    "estado_sistema": estado_txt,
                    "actualizado": datetime.now().isoformat(timespec="seconds"),
                })
            log("[WEB] Estado del sistema cambiado manualmente a %s" % estado_txt)
            self._enviar_json(200, {"ok": True, "estado_actual": construir_estado_actual()})

        elif ruta == "/api/registro/iniciar":
            nombre = limpiar_nombre(body.get("nombre", ""))
            rol = limpiar_nombre(body.get("rol", "")) or "Familiar"
            identificador = limpiar_nombre(body.get("identificador", "")) or "—"

            if len(nombre) < 2:
                self._enviar_json(400, {"error": "Escribe un nombre valido (minimo 2 letras)."})
                return

            carpeta = os.path.join(DIR_AUTORIZADOS, nombre)
            os.makedirs(carpeta, exist_ok=True)
            for arch in os.listdir(carpeta):
                os.remove(os.path.join(carpeta, arch))

            with lock_web:
                reg_estado.update({
                    "activo": True,
                    "nombre": nombre,
                    "rol": rol,
                    "identificador": identificador,
                    "capturadas": 0,
                    "total": TOTAL_MUESTRAS_REGISTRO,
                    "mensaje": f"Escaneando a {nombre}... Mira hacia la camara y mueve un poco el rostro.",
                    "completado": False,
                    "error": None,
                })
            log("[REGISTRO WEB] Iniciado escaneo facial para '%s' (%s)" % (nombre, rol))
            self._enviar_json(200, {"ok": True, "registro": dict(reg_estado)})

        elif ruta == "/api/registro/cancelar":
            with lock_web:
                nombre_cancel = reg_estado["nombre"]
                reg_estado.update({
                    "activo": False,
                    "mensaje": "Escaneo cancelado por el usuario.",
                    "completado": False,
                })
            if nombre_cancel:
                carpeta = os.path.join(DIR_AUTORIZADOS, nombre_cancel)
                if os.path.isdir(carpeta) and len(os.listdir(carpeta)) < TOTAL_MUESTRAS_REGISTRO:
                    shutil.rmtree(carpeta, ignore_errors=True)
            log("[REGISTRO WEB] Escaneo cancelado.")
            self._enviar_json(200, {"ok": True})

        elif ruta == "/api/usuarios/eliminar":
            nombre = limpiar_nombre(body.get("nombre", ""))
            if not nombre:
                self._enviar_json(400, {"error": "Nombre no especificado."})
                return

            carpeta = os.path.join(DIR_AUTORIZADOS, nombre)
            if os.path.isdir(carpeta):
                shutil.rmtree(carpeta, ignore_errors=True)

            meta = leer_meta_usuarios()
            if nombre in meta:
                del meta[nombre]
                guardar_meta_usuarios(meta)

            if detector_global:
                detector_global.entrenar_y_recargar(DIR_AUTORIZADOS)

            sincronizar_usuarios_firebase()
            log("[REGISTRO WEB] Persona eliminada y modelo reentrenado: %s" % nombre)
            self._enviar_json(200, {
                "ok": True,
                "usuarios": obtener_usuarios_registrados(),
            })
        else:
            self._enviar_json(404, {"error": "Ruta no encontrada"})


def iniciar_servidor_web():
    srv = ThreadingHTTPServer(("0.0.0.0", PUERTO_API_WEB), ManejadorWebAPI)
    hilo = threading.Thread(target=srv.serve_forever, daemon=True)
    hilo.start()
    log("[WEB API] Panel y API de registro activos en http://127.0.0.1:%d" % PUERTO_API_WEB)


def crear_cliente():
    try:
        return mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=config.CLIENT_ID)
    except AttributeError:
        return mqtt.Client(client_id=config.CLIENT_ID)


TAMANOS_RAW = {38400: (160, 120), 115200: (240, 240), 153600: (320, 240), 614400: (640, 480)}


def decodificar_frame(datos):
    if datos[:2] == b"\xff\xd8":
        return cv2.imdecode(np.frombuffer(datos, dtype=np.uint8), cv2.IMREAD_COLOR)
    medidas = TAMANOS_RAW.get(len(datos))
    if medidas is None:
        return None
    ancho, alto = medidas
    a = np.frombuffer(datos, dtype=np.uint8).reshape(alto, ancho, 2)
    if getattr(config, "RGB565_BIG_ENDIAN", True):
        a = a[:, :, ::-1]
    return cv2.cvtColor(np.ascontiguousarray(a), cv2.COLOR_BGR5652BGR)


def on_connect(client, userdata, flags, rc, *extra):
    if rc == 0 or "success" in str(rc).lower():
        log("[MQTT] Conectado al broker %s:%s" % (config.MQTT_HOST, config.MQTT_PORT))
        client.subscribe([
            (T_FRAME, 0), (T_PIR, 0), (T_DIST, 0), (T_SISTEMA, 0),
            (T_ESP32, 0), (T_CAM_ESTADO, 0), (T_ESTADO_ALARMA, 0),
        ])
        if fb:
            fb.actualizar_estado({
                "armado": ctx["armado"],
                "estado_sistema": "ARMADO" if ctx["armado"] else "DESARMADO",
                "alarma": ctx["alarma"],
                "usuarios_autorizados": obtener_usuarios_registrados(),
                "actualizado": datetime.now().isoformat(timespec="seconds"),
            })
    else:
        log("[MQTT] Conexion rechazada (%s). Revisa usuario/clave de Mosquitto." % rc)


def on_message(client, userdata, msg):
    global ultima_lectura_fb, rearmar_en
    t, p = msg.topic, msg.payload
    ahora_str = datetime.now().isoformat(timespec="seconds")

    if t == T_FRAME:
        item = (time.time(), bytes(p))
        while not frames.empty():
            try:
                frames.get_nowait()
            except queue.Empty:
                break
        try:
            frames.put_nowait(item)
        except queue.Full:
            pass
    elif t == T_PIR:
        ctx["pir"] = 1 if p.strip() == b"1" else 0
        if ctx["pir"] == 1 and ctx["armado"]:
            ctx["trigger"] = (time.time(), "PIR")
        if fb:
            fb.actualizar_estado({"pir": ctx["pir"], "actualizado": ahora_str})
    elif t == T_DIST:
        try:
            d = float(p)
        except ValueError:
            return
        previa = ctx["dist"]
        ctx["dist"] = d
        if ctx["armado"] and d < UMBRAL_DIST and (previa is None or previa >= UMBRAL_DIST):
            ctx["trigger"] = (time.time(), "ULTRASONICO")
        if fb:
            fb.actualizar_estado({"distancia_cm": d, "actualizado": ahora_str})
            ahora = time.time()
            intervalo = getattr(config, "INTERVALO_LECTURAS_FB_S", 5.0)
            if ahora - ultima_lectura_fb >= intervalo:
                ultima_lectura_fb = ahora
                fb.registrar_lectura(int(ahora * 1000), {
                    "timestamp": ahora_str,
                    "distancia_cm": d,
                    "pir": ctx["pir"],
                    "armado": ctx["armado"],
                    "alarma": ctx["alarma"],
                })
    elif t == T_SISTEMA:
        estado_txt = p.decode(errors="replace").strip().upper()
        ctx["armado"] = estado_txt == "ARMADO"
        if ctx["armado"]:
            rearmar_en = None
        else:
            ctx["trigger"] = None
        log("[ESTADO] Sistema %s" % estado_txt)
        if fb:
            etiqueta_fb = "DESARMADO (30s)" if (not ctx["armado"] and rearmar_en is not None) else estado_txt
            fb.actualizar_estado({
                "armado": ctx["armado"],
                "estado_sistema": etiqueta_fb,
                "actualizado": ahora_str,
            })
    elif t == T_ESTADO_ALARMA:
        ctx["alarma"] = p.decode(errors="replace").strip().upper()
        if fb:
            fb.actualizar_estado({"alarma": ctx["alarma"], "actualizado": ahora_str})
    elif t == T_CAM_ESTADO:
        ctx["cam"] = p.decode(errors="replace").strip()
        log("[ESTADO] ESP32-CAM %s" % ctx["cam"])
        if fb:
            fb.actualizar_estado({"cam": ctx["cam"], "actualizado": ahora_str})
    elif t == T_ESP32:
        ctx["esp32"] = p.decode(errors="replace").strip()
        log("[ESTADO] ESP32 %s" % ctx["esp32"])
        if fb:
            fb.actualizar_estado({"esp32": ctx["esp32"], "actualizado": ahora_str})


def main():
    global fb, detector_global, rearmar_en, mqtt_cliente_global
    for d in (DIR_CAPTURAS, DIR_LOGS, DIR_AUTORIZADOS):
        os.makedirs(d, exist_ok=True)

    detector_global = Detector(DIR_MODELOS, config.UMBRAL_CONFIANZA)
    detector_global.entrenar_y_recargar(DIR_AUTORIZADOS)
    log("[IA] Detector hibrido listo (LBPH <= %.1f, HOG >= %.0f%%)" % (detector_global.umbral_facial, detector_global.umbral_hog * 100))
    fb = FirebaseLogger(config.FIREBASE_URL)
    iniciar_servidor_web()

    cliente = crear_cliente()
    mqtt_cliente_global = cliente
    cliente.username_pw_set(config.MQTT_USER, config.MQTT_PASS)
    cliente.on_connect = on_connect
    cliente.on_message = on_message
    cliente.reconnect_delay_set(1, 30)
    try:
        cliente.connect(config.MQTT_HOST, config.MQTT_PORT, keepalive=60)
    except Exception as e:
        log("[MQTT] No se pudo conectar: %s" % e)
        return
    cliente.loop_start()

    ventana_rapida = min(getattr(config, "VENTANA", 3), 3)
    confirmacion_rapida = min(getattr(config, "FRAMES_CONFIRMACION", 2), 2)
    historial_intruso = deque(maxlen=ventana_rapida)
    historial_aut = deque(maxlen=2)
    ultima_alarma = 0.0
    mostrar = config.MOSTRAR_VENTANA
    log("[SISTEMA] Servidor listo. Esperando frames en '%s'" % T_FRAME)

    try:
        while True:
            if rearmar_en is not None and time.time() >= rearmar_en:
                rearmar_en = None
                ctx["armado"] = True
                ctx["trigger"] = None
                historial_intruso.clear()
                historial_aut.clear()
                cliente.publish(T_CMD_SISTEMA, "ARMAR")
                cliente.publish(T_SISTEMA, "ARMADO", retain=True)
                log("[SISTEMA] Pausa de %ds finalizada -> Sistema REARMADO automaticamente" % int(PAUSA_AUTORIZADO_S))
                if fb:
                    fb.actualizar_estado({
                        "armado": True,
                        "estado_sistema": "ARMADO",
                        "actualizado": datetime.now().isoformat(timespec="seconds"),
                    })

            try:
                ts, jpg = frames.get(timeout=0.1)
            except queue.Empty:
                if mostrar and (cv2.waitKey(1) & 0xFF) == ord("q"):
                    break
                continue

            img = decodificar_frame(jpg)
            if img is None:
                continue

            with lock_web:
                registrando = reg_estado["activo"]
                nombre_reg = reg_estado["nombre"]
                rol_reg = reg_estado["rol"]
                id_reg = reg_estado["identificador"]
                cap_actual = reg_estado["capturadas"]

            if registrando:
                rostro_gray, bbox = detector_global.extraer_rostro_gray(img)
                vista_reg = img.copy()
                if rostro_gray is not None and bbox is not None:
                    x, y, w, h = bbox
                    cap_actual += 1
                    carpeta = os.path.join(DIR_AUTORIZADOS, nombre_reg)
                    os.makedirs(carpeta, exist_ok=True)
                    cv2.imwrite(
                        os.path.join(carpeta, f"rostro_{cap_actual:02d}.jpg"),
                        rostro_gray,
                    )
                    cv2.rectangle(vista_reg, (x, y), (x + w, y + h), (248, 189, 56), 2)
                    cv2.putText(
                        vista_reg,
                        f"Escaneando {nombre_reg}: {cap_actual}/{TOTAL_MUESTRAS_REGISTRO}",
                        (8, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (248, 189, 56), 2,
                    )
                    log("[REGISTRO WEB] %s -> muestra %d/%d" % (nombre_reg, cap_actual, TOTAL_MUESTRAS_REGISTRO))

                    if cap_actual >= TOTAL_MUESTRAS_REGISTRO:
                        meta = leer_meta_usuarios()
                        meta[nombre_reg] = {
                            "rol": rol_reg,
                            "identificador": id_reg,
                            "fecha_registro": datetime.now().strftime("%Y-%m-%d %H:%M"),
                        }
                        guardar_meta_usuarios(meta)
                        detector_global.entrenar_y_recargar(DIR_AUTORIZADOS)
                        sincronizar_usuarios_firebase()
                        with lock_web:
                            reg_estado.update({
                                "activo": False,
                                "capturadas": cap_actual,
                                "completado": True,
                                "mensaje": f"¡Listo! {nombre_reg} registrado y modelo actualizado.",
                            })
                        log("[REGISTRO WEB] Completado y modelo entrenado para %s" % nombre_reg)
                    else:
                        with lock_web:
                            reg_estado.update({
                                "capturadas": cap_actual,
                                "mensaje": f"Capturando muestra {cap_actual} de {TOTAL_MUESTRAS_REGISTRO}...",
                            })
                else:
                    cv2.putText(
                        vista_reg,
                        "Acerca tu rostro a la camara...",
                        (8, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 200, 255), 2,
                    )
                    with lock_web:
                        reg_estado["mensaje"] = "Buscando rostro frente a la camara..."

                actualizar_preview_web(vista_reg)
                if mostrar:
                    try:
                        cv2.imshow("AuraGuard IA", vista_reg)
                        cv2.waitKey(1)
                    except cv2.error:
                        mostrar = False
                continue

            if not ctx["armado"]:
                restante = max(0, int(rearmar_en - time.time())) if rearmar_en else 0
                etiqueta_pausa = f"DESARMADO ({restante}s)" if rearmar_en else "DESARMADO"
                vista_pausa = detector_global.dibujar(img, [], etiqueta_pausa)
                actualizar_preview_web(vista_pausa)
                if mostrar:
                    try:
                        cv2.imshow("AuraGuard IA", vista_pausa)
                        if (cv2.waitKey(1) & 0xFF) == ord("q"):
                            break
                    except cv2.error:
                        mostrar = False
                continue

            dets = detector_global.detectar(img)
            ahora = time.time()
            trig = ctx["trigger"]
            disparador_activo = trig is not None and (ahora - trig[0] <= config.VERIFICACION_S)
            disparador = trig[1] if disparador_activo else "CAMARA"

            anotado = detector_global.dibujar(img, dets, "ARMADO")
            actualizar_preview_web(anotado)

            intrusos = [d for d in dets if not d.get("autorizado", False)]
            autorizados = [d for d in dets if d.get("autorizado", False)]

            # Requiere 2 frames consecutivos de la misma persona autorizada para desarmar
            if autorizados and not intrusos:
                historial_aut.append(autorizados[0].get("persona_id"))
            else:
                historial_aut.clear()

            if len(historial_aut) == 2 and historial_aut[0] is not None and historial_aut[0] == historial_aut[1]:
                nombre_aut = autorizados[0]["nombre"]
                ctx["armado"] = False
                rearmar_en = ahora + PAUSA_AUTORIZADO_S
                ctx["trigger"] = None
                historial_intruso.clear()
                historial_aut.clear()

                while not frames.empty():
                    try:
                        frames.get_nowait()
                    except queue.Empty:
                        break

                cliente.publish(T_SISTEMA, "DESARMADO", retain=True)
                cliente.publish(T_CMD_ALARMA, "OFF")
                cliente.publish(T_CMD_SERVO, "SUBIR")
                log("[IA] Rostro autorizado (%s): sistema DESARMADO por %ds y persiana SUBIDA" % (nombre_aut, int(PAUSA_AUTORIZADO_S)))

                img_b64 = frame_a_base64(anotado)
                reg_aut = {
                    "timestamp": datetime.now().isoformat(timespec="seconds"),
                    "deteccion": nombre_aut,
                    "accion": "ignorado_autorizado",
                    "disparador": disparador,
                    "distancia_cm": ctx["dist"],
                    "pir": ctx["pir"],
                    "imagen_b64": img_b64,
                }
                fb.registrar_evento(int(ahora * 1000), {k: v for k, v in reg_aut.items() if v is not None})
                fb.actualizar_estado({
                    "armado": False,
                    "estado_sistema": f"DESARMADO ({int(PAUSA_AUTORIZADO_S)}s)",
                    "alarma": "OFF",
                    "ia_ultima_decision": "ignorado_autorizado",
                    "ia_timestamp": reg_aut["timestamp"],
                })

                if mostrar:
                    try:
                        cv2.imshow("AuraGuard IA", anotado)
                        cv2.waitKey(1)
                    except cv2.error:
                        mostrar = False
                continue

            historial_intruso.append(1 if intrusos else 0)
            confirmado = sum(historial_intruso) >= confirmacion_rapida

            if confirmado and ctx["armado"] and ahora - ultima_alarma >= config.COOLDOWN_S:
                ultima_alarma = ahora
                confs = [d.get("confianza") for d in intrusos if d.get("confianza") is not None]
                img_b64 = frame_a_base64(anotado)
                registro = {
                    "timestamp": datetime.now().isoformat(timespec="seconds"),
                    "deteccion": intrusos[0].get("nombre", "INTRUSO"),
                    "accion": "alarma_ON",
                    "confianza": max(confs) if confs else None,
                    "n_detecciones": len(intrusos),
                    "disparador": disparador,
                    "modo_detector": detector_global.modo,
                    "distancia_cm": ctx["dist"],
                    "pir": ctx["pir"],
                    "imagen_b64": img_b64,
                }
                cliente.publish(T_CMD_ALARMA, "ON")
                cliente.publish(T_CMD_SERVO, "BAJAR")
                registro_mqtt = {k: v for k, v in registro.items() if k != "imagen_b64" and v is not None}
                cliente.publish(T_DECISION, json.dumps(registro_mqtt))
                log("[ACTUADOR] IA detecta intruso (%s) -> alarma activada y persiana BAJADA (60 s)" % disparador)
                fb.registrar_evento(int(ahora * 1000), {k: v for k, v in registro.items() if v is not None})
                fb.actualizar_estado({
                    "ia_ultima_decision": "alarma_ON",
                    "ia_timestamp": registro["timestamp"],
                    "alarma": "ON",
                })
                if config.GUARDAR_CAPTURAS:
                    ruta = os.path.join(DIR_CAPTURAS, "alarma_%s.jpg" % datetime.now().strftime("%Y%m%d_%H%M%S"))
                    cv2.imwrite(ruta, anotado)
                ctx["trigger"] = None
                historial_intruso.clear()
            elif trig and not intrusos and not disparador_activo:
                registro = {
                    "timestamp": datetime.now().isoformat(timespec="seconds"),
                    "deteccion": "ninguna",
                    "accion": "descartado_sin_persona",
                    "disparador": trig[1],
                    "modo_detector": detector_global.modo,
                }
                cliente.publish(T_DECISION, json.dumps(registro))
                fb.registrar_evento(int(ahora * 1000), registro)
                ctx["trigger"] = None

            if mostrar:
                try:
                    cv2.imshow("AuraGuard IA", anotado)
                    tecla = cv2.waitKey(1) & 0xFF
                    if tecla == ord("q"):
                        break
                except cv2.error:
                    mostrar = False
    except KeyboardInterrupt:
        pass
    finally:
        log("[SISTEMA] Cerrando servidor...")
        cliente.loop_stop()
        cliente.disconnect()
        try:
            cv2.destroyAllWindows()
        except cv2.error:
            pass


if __name__ == "__main__":
    main()
