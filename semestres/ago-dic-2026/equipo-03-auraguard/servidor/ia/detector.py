# ============================================
# Proyecto:  AuraGuard - Sistema de Seguridad Transportable
# Archivo:   ia/detector.py
# Objetivo:  Reconocimiento facial multiescala (HOG + LBP espacial 4x4 + Estructura Z-Score).
# Equipo:    Equipo 03 - Andre (23240369), Victor (23240496)
# ============================================

import json
import os
import cv2
import numpy as np


class Detector:
    def __init__(self, dir_modelos, umbral=0.68, umbral_facial=85.0, umbral_hog=0.75):
        self.dir_modelos = dir_modelos
        self.umbral = umbral
        self.umbral_facial = umbral_facial
        self.umbral_hog = umbral_hog

        self.face_cascade = cv2.CascadeClassifier(
            cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
        )
        self.clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
        self.hog = cv2.HOGDescriptor((128, 128), (32, 32), (16, 16), (16, 16), 9)

        proto = os.path.join(dir_modelos, "MobileNetSSD_deploy.prototxt")
        model = os.path.join(dir_modelos, "MobileNetSSD_deploy.caffemodel")
        if os.path.isfile(proto) and os.path.isfile(model):
            self.net = cv2.dnn.readNetFromCaffe(proto, model)
            self.modo = "ssd"
        else:
            self.net = None
            self.modo = "haar"

        self.reconocedor = None
        self.etiquetas = {}
        self.plantillas = {}
        self.cargar_modelo_facial()

    def _recortar_zona_facial(self, gris, x, y, w, h):
        """Recorta el nucleo facial (cejas, ojos, nariz, boca) eliminando pelo, orejas y fondo."""
        dx = int(w * 0.10)
        dy_sup = int(h * 0.08)
        dy_inf = int(h * 0.08)
        x1 = max(0, x + dx)
        x2 = min(gris.shape[1], x + w - dx)
        y1 = max(0, y + dy_sup)
        y2 = min(gris.shape[0], y + h - dy_inf)
        if (x2 - x1) < 30 or (y2 - y1) < 30:
            return gris[y : y + h, x : x + w]
        return gris[y1:y2, x1:x2]

    def _normalizar_rostro(self, recorte_gris):
        """Redimensiona a 128x128, suaviza ruido JPEG y normaliza iluminacion con CLAHE."""
        res = cv2.resize(recorte_gris, (128, 128))
        suave = cv2.GaussianBlur(res, (3, 3), 0)
        return self.clahe.apply(suave)

    def _vector_hog(self, rostro_128):
        vec = self.hog.compute(rostro_128).flatten().astype(np.float32)
        norma = float(np.linalg.norm(vec))
        return vec / norma if norma > 1e-6 else vec

    def _vector_lbp(self, rostro_128):
        """Histograma LBP espacial en cuadricula 4x4 tolerante a desplazamientos leves."""
        c = rostro_128[1:-1, 1:-1]
        lbp = (
            ((rostro_128[:-2, :-2] >= c).astype(np.uint8) << 7)
            | ((rostro_128[:-2, 1:-1] >= c).astype(np.uint8) << 6)
            | ((rostro_128[:-2, 2:] >= c).astype(np.uint8) << 5)
            | ((rostro_128[1:-1, 2:] >= c).astype(np.uint8) << 4)
            | ((rostro_128[2:, 2:] >= c).astype(np.uint8) << 3)
            | ((rostro_128[2:, 1:-1] >= c).astype(np.uint8) << 2)
            | ((rostro_128[2:, :-2] >= c).astype(np.uint8) << 1)
            | ((rostro_128[1:-1, :-2] >= c).astype(np.uint8))
        )
        hists = []
        paso = lbp.shape[0] // 4
        for i in range(4):
            for j in range(4):
                bloque = lbp[i * paso : (i + 1) * paso, j * paso : (j + 1) * paso]
                h, _ = np.histogram(bloque, bins=32, range=(0, 256))
                hists.append(h.astype(np.float32))
        vec = np.concatenate(hists)
        norma = float(np.linalg.norm(vec))
        return vec / norma if norma > 1e-6 else vec

    def _vector_estructura(self, rostro_128):
        """Firma estructural normalizada 32x32 de luces y sombras faciales."""
        peq = cv2.resize(rostro_128, (32, 32)).astype(np.float32)
        peq = cv2.GaussianBlur(peq, (3, 3), 0).flatten()
        peq -= float(np.mean(peq))
        norma = float(np.linalg.norm(peq))
        return peq / norma if norma > 1e-6 else peq

    def _generar_variantes(self, rostro_128):
        """Genera variantes de escala y angulo para compensar distancia a la camara."""
        base = cv2.resize(rostro_128, (128, 128))
        variantes = [base, cv2.flip(base, 1)]
        z_in = cv2.resize(base[7:121, 7:121], (128, 128))
        variantes.extend([z_in, cv2.flip(z_in, 1)])
        up = cv2.resize(base[0:118, 5:123], (128, 128))
        down = cv2.resize(base[10:128, 5:123], (128, 128))
        variantes.extend([up, down])
        return variantes

    def cargar_modelo_facial(self):
        ruta_json = os.path.join(self.dir_modelos, "etiquetas_faciales.json")
        ruta_npz = os.path.join(self.dir_modelos, "plantillas_biometricas.npz")
        ruta_yml = os.path.join(self.dir_modelos, "modelo_facial.yml")

        if os.path.isfile(ruta_json) and os.path.isfile(ruta_npz):
            try:
                with open(ruta_json, "r", encoding="utf-8") as f:
                    self.etiquetas = json.load(f)
                plantillas = {}
                with np.load(ruta_npz) as data:
                    for idx_str, nombre in self.etiquetas.items():
                        k_hog = f"hog_{idx_str}"
                        k_lbp = f"lbp_{idx_str}"
                        k_cor = f"cor_{idx_str}"
                        if k_hog in data and k_lbp in data and k_cor in data:
                            plantillas[nombre] = {
                                "hog": data[k_hog],
                                "lbp": data[k_lbp],
                                "cor": data[k_cor],
                            }
                self.plantillas = plantillas

                if os.path.isfile(ruta_yml) and hasattr(cv2, "face"):
                    rec = cv2.face.LBPHFaceRecognizer_create()
                    rec.read(ruta_yml)
                    self.reconocedor = rec
                return len(self.plantillas) > 0
            except Exception:
                pass

        self.reconocedor = None
        self.etiquetas = {}
        self.plantillas = {}
        return False

    def extraer_rostro_gray(self, img):
        """Devuelve (rostro_128x128_normalizado, (x, y, w, h)) del rostro mas grande o (None, None)."""
        gris = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        caras = self.face_cascade.detectMultiScale(
            gris, scaleFactor=1.12, minNeighbors=6, minSize=(55, 55)
        )
        if len(caras) == 0:
            return None, None
        x, y, w, h = max(caras, key=lambda c: c[2] * c[3])
        zona = self._recortar_zona_facial(gris, int(x), int(y), int(w), int(h))
        recorte = self._normalizar_rostro(zona)
        return recorte, (int(x), int(y), int(w), int(h))

    def entrenar_y_recargar(self, dir_autorizados):
        """Entrena las plantillas multiescala (HOG + LBP + Estructura) desde autorizados/."""
        os.makedirs(self.dir_modelos, exist_ok=True)
        ruta_yml = os.path.join(self.dir_modelos, "modelo_facial.yml")
        ruta_json = os.path.join(self.dir_modelos, "etiquetas_faciales.json")
        ruta_npz = os.path.join(self.dir_modelos, "plantillas_biometricas.npz")

        rostros = []
        ids = []
        etiquetas = {}
        npz_dict = {}
        id_actual = 0

        if os.path.isdir(dir_autorizados):
            for nombre in sorted(os.listdir(dir_autorizados)):
                carpeta = os.path.join(dir_autorizados, nombre)
                if not os.path.isdir(carpeta):
                    continue
                archivos = [
                    f for f in sorted(os.listdir(carpeta))
                    if f.lower().endswith((".jpg", ".jpeg", ".png"))
                ]
                if not archivos:
                    continue

                etiquetas[str(id_actual)] = nombre
                v_hog, v_lbp, v_cor = [], [], []

                for arch in archivos:
                    im = cv2.imread(os.path.join(carpeta, arch), cv2.IMREAD_GRAYSCALE)
                    if im is not None:
                        for var in self._generar_variantes(im):
                            rostros.append(var)
                            ids.append(id_actual)
                            v_hog.append(self._vector_hog(var))
                            v_lbp.append(self._vector_lbp(var))
                            v_cor.append(self._vector_estructura(var))

                if v_hog:
                    npz_dict[f"hog_{id_actual}"] = np.vstack(v_hog)
                    npz_dict[f"lbp_{id_actual}"] = np.vstack(v_lbp)
                    npz_dict[f"cor_{id_actual}"] = np.vstack(v_cor)
                id_actual += 1

        if not rostros:
            for r in (ruta_yml, ruta_json, ruta_npz):
                if os.path.isfile(r):
                    os.remove(r)
            self.reconocedor = None
            self.etiquetas = {}
            self.plantillas = {}
            return 0

        with open(ruta_json, "w", encoding="utf-8") as f:
            json.dump(etiquetas, f, ensure_ascii=False, indent=2)
        np.savez(ruta_npz, **npz_dict)

        if hasattr(cv2, "face"):
            rec = cv2.face.LBPHFaceRecognizer_create()
            rec.train(rostros, np.array(ids))
            rec.write(ruta_yml)

        self.cargar_modelo_facial()
        return len(etiquetas)

    def _evaluar_identidad(self, rostro_128):
        """Evalua similitud combinada contra cada persona registrada."""
        vec_hog = self._vector_hog(rostro_128)
        vec_lbp = self._vector_lbp(rostro_128)
        vec_cor = self._vector_estructura(rostro_128)

        mejor_nombre = None
        mejor_score = 0.0
        mejor_hog = 0.0
        mejor_lbp = 0.0

        for nombre, p in self.plantillas.items():
            s_hog = float(np.max(p["hog"] @ vec_hog))
            s_lbp = float(np.max(p["lbp"] @ vec_lbp))
            s_cor = float(np.max(p["cor"] @ vec_cor))
            score = 0.45 * s_hog + 0.35 * s_lbp + 0.20 * s_cor

            if score > mejor_score:
                mejor_score = score
                mejor_nombre = nombre
                mejor_hog = s_hog
                mejor_lbp = s_lbp

        es_valido = (
            mejor_nombre is not None
            and mejor_score >= self.umbral_hog
            and mejor_hog >= 0.72
            and mejor_lbp >= 0.76
        )
        return es_valido, mejor_nombre, mejor_score

    def detectar(self, img):
        alto, ancho = img.shape[:2]
        gris = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        caras = self.face_cascade.detectMultiScale(
            gris, scaleFactor=1.12, minNeighbors=6, minSize=(55, 55)
        )

        resultados = []
        if len(caras) > 0:
            for (x, y, w, h) in caras:
                zona = self._recortar_zona_facial(gris, int(x), int(y), int(w), int(h))
                rostro = self._normalizar_rostro(zona)
                autorizado = False
                nombre = "INTRUSO"
                etiqueta = None
                conf = 0.90

                if len(self.plantillas) > 0:
                    es_valido, cand, score = self._evaluar_identidad(rostro)
                    if es_valido:
                        autorizado = True
                        etiqueta = cand
                        nombre = f"{cand} ({score * 100:.0f}%)"
                    else:
                        nombre = f"INTRUSO ({score * 100:.0f}%)"

                resultados.append({
                    "box": (int(x), int(y), int(x + w), int(y + h)),
                    "confianza": conf,
                    "autorizado": autorizado,
                    "nombre": nombre,
                    "persona_id": etiqueta,
                })
            return resultados

        # Respaldo solo con MobileNetSSD (clase 15 = persona) y tamano minimo para descartar manos
        if self.modo == "ssd" and self.net is not None:
            blob = cv2.dnn.blobFromImage(
                cv2.resize(img, (300, 300)), 0.007843, (300, 300), 127.5
            )
            self.net.setInput(blob)
            dets = self.net.forward()
            for i in range(dets.shape[2]):
                conf = float(dets[0, 0, i, 2])
                clase = int(dets[0, 0, i, 1])
                if clase == 15 and conf >= self.umbral:
                    box = dets[0, 0, i, 3:7] * np.array([ancho, alto, ancho, alto])
                    x1, y1, x2, y2 = box.astype("int")
                    x1, y1 = max(0, x1), max(0, y1)
                    x2, y2 = min(ancho, x2), min(alto, y2)
                    if (x2 - x1) >= 45 and (y2 - y1) >= 65:
                        resultados.append({
                            "box": (x1, y1, x2, y2),
                            "confianza": conf,
                            "autorizado": False,
                            "nombre": "INTRUSO",
                            "persona_id": None,
                        })
        return resultados

    def dibujar(self, img, dets, estado_texto=""):
        salida = img.copy()
        alto = salida.shape[0]
        for d in dets:
            x1, y1, x2, y2 = d["box"]
            aut = d.get("autorizado", False)
            color = (34, 197, 94) if aut else (0, 0, 255)
            etiqueta = d.get("nombre", "AUTORIZADO" if aut else "INTRUSO")
            cv2.rectangle(salida, (x1, y1), (x2, y2), color, 2)
            pos_y = y1 - 8 if y1 > 24 else min(alto - 28, y2 + 18)
            cv2.putText(
                salida, etiqueta, (x1, pos_y),
                cv2.FONT_HERSHEY_SIMPLEX, 0.55, color, 2
            )
        if estado_texto:
            cv2.putText(
                salida, f"AuraGuard: {estado_texto}", (8, max(20, alto - 10)),
                cv2.FONT_HERSHEY_SIMPLEX, 0.50, (56, 189, 248), 2
            )
        return salida
