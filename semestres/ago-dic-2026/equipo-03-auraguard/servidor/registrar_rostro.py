import json
import os
import time
import cv2
import numpy as np
import paho.mqtt.client as mqtt
import config

BASE = os.path.dirname(os.path.abspath(__file__))
DIR_MODELOS = os.path.join(BASE, "modelos")
DIR_AUTORIZADOS = os.path.join(BASE, "autorizados")
os.makedirs(DIR_MODELOS, exist_ok=True)
os.makedirs(DIR_AUTORIZADOS, exist_ok=True)

cascada = cv2.CascadeClassifier(os.path.join(cv2.data.haarcascades, "haarcascade_frontalface_default.xml"))
TAMANOS_RAW = {38400: (160, 120), 115200: (240, 240), 153600: (320, 240), 614400: (640, 480)}

META_MUESTRAS = 40
INTERVALO_CAPTURA_S = 0.20  # pausa entre fotos para capturar distintos angulos

nombre_persona = input("Escribe el nombre de la persona a registrar: ").strip()
if not nombre_persona:
    print("Nombre no valido. Cancelando.")
    raise SystemExit(1)

dir_persona = os.path.join(DIR_AUTORIZADOS, nombre_persona)
os.makedirs(dir_persona, exist_ok=True)

# Si ya tenia fotos previas, continua la numeracion sin borrarlas
existentes = [f for f in os.listdir(dir_persona) if f.lower().endswith(".jpg")]
contador_inicial = len(existentes)
muestras_nuevas = 0
ultima_captura = 0.0


def decodificar(datos):
    if datos[:2] == b"\xff\xd8":
        return cv2.imdecode(np.frombuffer(datos, dtype=np.uint8), cv2.IMREAD_COLOR)
    med = TAMANOS_RAW.get(len(datos))
    if not med:
        return None
    a = np.frombuffer(datos, dtype=np.uint8).reshape(med[1], med[0], 2)[:, :, ::-1]
    return cv2.cvtColor(np.ascontiguousarray(a), cv2.COLOR_BGR5652BGR)


def guardar_img_unicode(ruta, img):
    ok, buf = cv2.imencode(".jpg", img)
    if ok:
        buf.tofile(ruta)


def leer_img_unicode(ruta):
    datos = np.fromfile(ruta, dtype=np.uint8)
    return cv2.imdecode(datos, cv2.IMREAD_GRAYSCALE)


def on_message(client, userdata, msg):
    global muestras_nuevas, ultima_captura
    if muestras_nuevas >= META_MUESTRAS:
        return
    ahora = time.time()
    if ahora - ultima_captura < INTERVALO_CAPTURA_S:
        return

    img = decodificar(msg.payload)
    if img is None:
        return

    gris = cv2.equalizeHist(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY))
    caras = cascada.detectMultiScale(gris, 1.1, 5, minSize=(36, 36))
    for (x, y, w, h) in caras:
        rostro = cv2.resize(gris[y:y+h, x:x+w], (150, 150))
        muestras_nuevas += 1
        ultima_captura = ahora
        num = contador_inicial + muestras_nuevas
        guardar_img_unicode(os.path.join(dir_persona, f"muestra_{num:03d}.jpg"), rostro)
        cv2.rectangle(img, (x, y), (x+w, y+h), (0, 255, 0), 2)
        print(f"[CAPTURA - {nombre_persona}] Muestra {muestras_nuevas}/{META_MUESTRAS}")
        break

    cv2.imshow(f"Registrando a {nombre_persona} - Mueve ligeramente tu rostro", img)
    cv2.waitKey(1)


try:
    cli = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="AuraGuard_Trainer")
except AttributeError:
    cli = mqtt.Client(client_id="AuraGuard_Trainer")

cli.username_pw_set(config.MQTT_USER, config.MQTT_PASS)
cli.on_message = on_message
cli.connect(config.MQTT_HOST, config.MQTT_PORT, 60)
cli.subscribe("auraguard/cam/frame")
cli.loop_start()

print(f"[INFO] Mirando a la ESP32-CAM para registrar a '{nombre_persona}'...")
print("[TIP] Gira un poco la cara a los lados y cambia la distancia mientras captura.")
while muestras_nuevas < META_MUESTRAS:
    time.sleep(0.05)

cli.loop_stop()
cli.disconnect()
cv2.destroyAllWindows()

# Entrenar el modelo con TODAS las personas registradas en servidor/autorizados/
todas_imagenes = []
todas_etiquetas = []
mapa_etiquetas = {}

personas = sorted([d for d in os.listdir(DIR_AUTORIZADOS) if os.path.isdir(os.path.join(DIR_AUTORIZADOS, d))])
for idx, persona in enumerate(personas):
    carpeta = os.path.join(DIR_AUTORIZADOS, persona)
    archivos = [f for f in os.listdir(carpeta) if f.lower().endswith((".jpg", ".png"))]
    if not archivos:
        continue
    mapa_etiquetas[str(idx)] = persona
    for arch in archivos:
        im = leer_img_unicode(os.path.join(carpeta, arch))
        if im is not None:
            todas_imagenes.append(im)
            todas_etiquetas.append(idx)

reconocedor = cv2.face.LBPHFaceRecognizer_create()
reconocedor.train(todas_imagenes, np.array(todas_etiquetas, dtype=np.int32))

ruta_modelo = os.path.join(DIR_MODELOS, "modelo_facial.yml")
ruta_json = os.path.join(DIR_MODELOS, "etiquetas_faciales.json")
reconocedor.save(ruta_modelo)
with open(ruta_json, "w", encoding="utf-8") as f:
    json.dump(mapa_etiquetas, f, ensure_ascii=False, indent=2)

print(f"\n[LISTO] Modelo actualizado con {len(todas_imagenes)} fotos totales.")
print(f"[USUARIOS AUTORIZADOS] {list(mapa_etiquetas.values())}")