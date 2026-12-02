# Proyecto: AuraGuard (Versión Final)

**Sistema de Seguridad Transportable (Monitoreo, Alerta y Bloqueo) — ESP32-CAM + IA + Web**

---

## Descripción General

**AuraGuard** es un prototipo de domótica y seguridad inteligente diseñado para la protección perimetral y el control de accesos. El sistema integra sensores físicos, una cámara **ESP32-CAM**, un **servidor Python con OpenCV** (reconocimiento facial biométrico multiescala) y un **panel web en tiempo real conectado a Firebase** para distinguir entre **personas autorizadas** e **intrusos**, activando actuadores locales y registrando evidencias en la nube.

El sistema trabaja con **cuatro componentes principales**:

* **ESP32 (sensores y actuadores):** PIR, ultrasónico, receptor IR, servo, zumbador y relé. Al detectar presencia, avisa por MQTT y solicita captura a la cámara.
* **ESP32-CAM:** captura fotogramas (`320×240`) y los publica en `auraguard/cam/frame`.
* **Servidor Python (PC):** recibe el frame, normaliza iluminación con **CLAHE** y valida la identidad mediante un comparador biométrico multiescala (**HOG + LBP espacial 4×4 + Estructura Z-Score**). Publica la decisión en `auraguard/actuadores/alarma/cmd` y sincroniza los datos con Firebase.
* **Panel Web (`web/index.html`):** dashboard conectado a Firebase Realtime Database para armar/desarmar el sistema, monitorear sensores en vivo, registrar personas autorizadas (15 muestras guiadas) y gestionar el historial de evidencias.

---

## Arquitectura del Sistema

```
 Sensores (PIR / Ultrasónico / IR)
              │
        ESP32 (sensores) ──MQTT──►  Mosquitto  ◄──MQTT── Servidor Python (OpenCV + IA)
              ▲                   (broker local)                │         │
              │                          ▲                      │         ├──► Firebase RTDB
              │                          │                      │         │    (Evidencias / Estado)
              │                   ESP32-CAM ──frame──►  auraguard/cam/frame         │
              │                                                 │                   ▼
              └──── auraguard/actuadores/alarma/cmd = ON ◄──────┘            Panel Web (index.html)
                    (servo + zumbador + relé responden)                      (Control y Registro Facial)
```

**Flujo:** sensor detecta → la ESP32 pide foto → la ESP32-CAM publica el frame → el servidor evalúa identidad facial → si es autorizado mantiene alarma apagada; si es intruso activa actuadores y sube evidencia a Firebase.

---

## Tabla HAL

| # | Componente | Tipo | Pin | Tópico publicación | Tópico suscripción | Unidad | Rango |
|---|---|---|---|---|---|---|---|
| 1 | Sensor PIR HC-SR501 | Sensor | GPIO 13 | `auraguard/sensores/pir` | — | binario | 0 / 1 |
| 2 | Ultrasónico HC-SR04 | Sensor | TRIG 12 / ECHO 14 | `auraguard/sensores/distancia` | — | cm | 2 – 400 |
| 3 | Receptor IR VS1838B | Sensor | GPIO 19 | `auraguard/sensores/ir` | — | código NEC | hex |
| 4 | Servomotor SG90 | Actuador | GPIO 5 | `auraguard/actuadores/servo/estado` | `auraguard/actuadores/servo/cmd` | grados | 0 – 180 |
| 5 | Zumbador pasivo | Actuador | GPIO 15 | `auraguard/actuadores/zumbador/estado` | `auraguard/actuadores/zumbador/cmd` | on/off (2 kHz) | 0 / 1 |
| 6 | Módulo relé | Actuador | GPIO 18 | `auraguard/actuadores/rele/estado` | `auraguard/actuadores/rele/cmd` | binario | 0 / 1 |
| 7 | Alarma (servo + zumbador + relé) | Actuador | — | `auraguard/actuadores/alarma/estado` | `auraguard/actuadores/alarma/cmd` | on/off | ON / OFF |
| 8 | Armado del sistema | Estado | — | `auraguard/estado/sistema` | `auraguard/sistema/cmd` | texto | ARMAR / DESARMAR |
| 9 | ESP32-CAM OV2640 | Cámara | internos | `auraguard/cam/frame`, `auraguard/estado/cam` | `auraguard/cam/cmd` | imagen | 320×240 |

---

## Evidencia del Circuito Físico y Carcasa Final

*Montaje de componentes en protoboard para validación de hardware (Sprint 1).*

![Circuito del Sprint 1](Circuito.jpg)

*Integración de las dos placas: ESP32 de sensores/actuadores + ESP32-CAM (Sprint 2).*

![Montaje Sprint 2](docs/evidencias/s2_montaje.jpg)

*Carcasa final ensamblada en madera con sensor PIR, ultrasónico HC-SR04 y ESP32-CAM integrados.*

![Carcasa Final](docs/evidencias/final_carcasa.jpg)

---

## Evidencia: Reconocimiento Facial y Panel Web

*Panel web en vivo mostrando telemetría de sensores, estado de nodos y reconocimiento positivo de usuario autorizado.*

![Panel Web Autorizado](docs/evidencias/final_web_autorizado.jpg)

*Detección de intruso por la IA, activación automática de alarma y registro en el historial de evidencias en Firebase.*

![Panel Web Intruso](docs/evidencias/final_web_intruso.jpg)

---

## Evidencia: Datos en Broker MQTT y Logs de Decisión

*Consola de Mosquitto mostrando los tópicos de sensores, estado y cámara.*

![Consola MQTT](docs/evidencias/s2_cam_mqtt.png)

*Salida del servidor (`servidor/logs/decisiones.log`) durante la validación biométrica:*

```
2026-12-01 [MQTT] Conectado al broker localhost:1883
2026-12-01 [ESTADO] Sistema ARMADO
2026-12-01 [ESTADO] ESP32 ONLINE
2026-12-01 [ESTADO] ESP32-CAM ONLINE
...
2026-12-01 [FRAME] #42 320x240 -> [IA] Andre Paulin (86%) - ACCESO AUTORIZADO
2026-12-01 [FRAME] #89 320x240 -> [IA] INTRUSO (64%)
2026-12-01 [ACTUADOR] IA detecta intruso -> publico auraguard/actuadores/alarma/cmd = ON => alarma activada
```

---

## Estructura del Repositorio

```
equipo-03-Andre-Victor/
├── firmware/
│   ├── main.py               ← ESP32 de sensores y actuadores
│   ├── config.example.py     ← plantilla (el config.py real NO se sube)
│   ├── hal/                  ← sensores.py y actuadores.py
│   ├── cam/                  ← ESP32-CAM (main.py y camara.py)
│   └── pruebas/              ← test de cámara, decodificador IR, versión Sprint 1
├── servidor/
│   ├── mqtt_bridge.py        ← recibe frames, evalúa identidad y publica al actuador
│   ├── ia/detector.py        ← reconocimiento facial multiescala (HOG + LBP + Z-Score)
│   ├── firebase_logger.py    ← sincronización de telemetría, usuarios y evidencias
│   ├── modelos/              ← plantillas biométricas y etiquetas generadas
│   ├── autorizados/          ← muestras faciales registradas (15 fotos/persona)
│   └── requirements.txt
├── web/
│   └── index.html            ← panel web en vivo, registro facial e historial
├── firebase/                 ← reglas.json y esquema.md
├── docs/evidencias/          ← capturas y fotografías del proyecto
└── README.md
```

---

## Cómo Ejecutar

1. **Broker MQTT:** `"C:\Program Files\mosquitto\mosquitto.exe" -c C:\mosquitto.conf -v`
2. **ESP32 de sensores:** subir `firmware/main.py`, la carpeta `hal/` y un `config.py` creado desde `config.example.py`.
3. **ESP32-CAM:** subir `firmware/cam/main.py` (como `main.py`), `camara.py` y su `config.py`.
4. **Servidor de IA:**
   ```bash
   cd servidor
   py -m pip install -r requirements.txt
   py mqtt_bridge.py
   ```
5. **Panel Web:** abrir `web/index.html` en el navegador.

---

## Estado Final del Proyecto

- [x] ESP32-CAM publicando frames por MQTT
- [x] ESP32 suscrita a tópicos de comando (servo, relé, zumbador, alarma, sistema)
- [x] Reconocimiento facial multiescala (autorizados vs. intrusos) con OpenCV
- [x] Detección → alarma probada de extremo a extremo
- [x] Decisiones de la IA, telemetría y evidencias sincronizadas en Firebase
- [x] Panel web completo con registro facial guiado y gestión de historial
- [x] Carcasa física terminada e integrada

---

## Equipo

**Equipo 03 — Sistemas Programables, ISC TecNM León (ago-dic 2026)**

| Integrante | Matrícula |
|---|---|
| Andre | 23240369 |
| Victor | 23240496 |
````[cite: 1, 2, 3]
