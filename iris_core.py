#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
iris_core.py
============

Toda la logica de Iris que NO depende de como se recibe el mensaje del
usuario: hablar con Ollama, parsear su respuesta, resolver el gesto final
contra emotions.json, mantener el Modelfile dinamico y mandar el frame por
serial al Arduino.

Este modulo es el que de verdad implementa el contrato descripto en
emotions.json ("la fuente de verdad de los colores/efectos de Iris").
Tanto iris-bridge.py (la consola interactiva) como app.py (la interfaz
web) importan de aca en vez de reimplementar la logica, para que nunca
se desincronicen entre si.

    IrisAI: Nonverbal communication experiment with a small language model
    Copyright (C) 2026  Sergio Ruiz

    This program is free software: you can redistribute it and/or modify
    it under the terms of the GNU General Public License as published by
    the Free Software Foundation, either version 3 of the License, or
    (at your option) any later version.

    This program is distributed in the hope that it will be useful,
    but WITHOUT ANY WARRANTY; without even the implied warranty of
    MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
    GNU General Public License for more details.

    You should have received a copy of the GNU General Public License
    along with this program.  If not, see <https://www.gnu.org/licenses/>.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from collections import deque
from pathlib import Path
from typing import Optional

import requests

try:
    import serial
except ImportError:
    serial = None



# CONFIGURACION
PROJECT_DIR = Path(__file__).resolve().parent

CONFIG = {
    "ollama_model": "iris",
    "ollama_url": "http://localhost:11434/api/chat",
    "ollama_timeout_s": 120,
    "ollama_keep_alive": "30m",
    "conversation_history_size": 10,

    "serial_port": "COM7",
    "baud_rate": 9600,
    "serial_reset_wait_s": 2.0,

    "emotions_path": PROJECT_DIR / "emotions.json",
    "descriptions_path": PROJECT_DIR / "emotions-descriptions.json",
    "modelfile_template_path": PROJECT_DIR / "Modelfile",
    "modelfile_generated_path": PROJECT_DIR / "Modelfile.generated",

    "vocabulary_placeholder": "{{EMOTION_VOCABULARY}}",
}



# UTILIDADES DE JSON (lectura/escritura atomica)
def load_json(path: Path) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def save_json_atomic(path: Path, data: dict) -> None:
    fd, tmp_path = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.write("\n")
        os.replace(tmp_path, path)
    except Exception:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise


def init_speed_keys(emotions_data: dict) -> None:
    """Hay que llamar esto una vez despues de cargar emotions.json (tanto
    en la CLI como en la app web) para que get_or_register_emotion sepa
    que velocidades son validas al registrar una emocion nueva."""
    global CONFIG_SPEEDS_KEYS
    CONFIG_SPEEDS_KEYS = list(emotions_data["speeds"].keys())


CONFIG_SPEEDS_KEYS: list[str] = []


# GENERACION DINAMICA DEL MODELFILE
def build_vocabulary_block(emotions_data: dict, descriptions_data: dict) -> str:
    emotions = emotions_data.get("emotions", {})
    lines = []
    for name, entry in emotions.items():
        r, g, b = entry["rgb"]
        lines.append(f"- {name} (rgb:{r},{g},{b} efecto:{entry['effect']} vel:{entry['speed']})")
    return "\n".join(lines)


def generate_modelfile(emotions_data: dict, descriptions_data: dict) -> Path:
    template_path = CONFIG["modelfile_template_path"]
    if not template_path.exists():
        raise FileNotFoundError(
            f"No se encontro la plantilla del Modelfile en {template_path}"
        )

    template_text = template_path.read_text(encoding="utf-8")
    placeholder = CONFIG["vocabulary_placeholder"]
    if placeholder not in template_text:
        print(
            f"[AVISO] '{placeholder}' no aparece en {template_path.name}; "
            "el vocabulario no se va a insertar en ningun lado."
        )

    vocab_block = build_vocabulary_block(emotions_data, descriptions_data)
    generated_text = template_text.replace(placeholder, vocab_block)

    out_path = CONFIG["modelfile_generated_path"]
    out_path.write_text(generated_text, encoding="utf-8")
    return out_path


def rebuild_ollama_model(modelfile_path: Path) -> bool:
    ollama_bin = shutil.which("ollama")
    if ollama_bin is None:
        print("[AVISO] No se encontro el ejecutable 'ollama' en el PATH; "
              "se omite la reconstruccion del modelo.")
        return False

    print(f"[INFO] Reconstruyendo el modelo '{CONFIG['ollama_model']}' "
          f"con {modelfile_path.name} ...")
    try:
        result = subprocess.run(
            [ollama_bin, "create", CONFIG["ollama_model"], "-f", str(modelfile_path)],
            capture_output=True,
            text=True,
            timeout=180,
        )
    except subprocess.TimeoutExpired:
        print("[ERROR] `ollama create` tardo demasiado y se cancelo.")
        return False

    if result.returncode != 0:
        print("[ERROR] `ollama create` fallo:")
        print(result.stderr.strip())
        return False

    print("[INFO] Modelo reconstruido correctamente.")
    return True


def warm_up_model() -> None:
    generate_url = CONFIG["ollama_url"].replace("/api/chat", "/api/generate")
    print("[INFO] Precalentando el modelo (puede tardar la primera vez)...")
    try:
        resp = requests.post(
            generate_url,
            json={
                "model": CONFIG["ollama_model"],
                "prompt": "",
                "keep_alive": CONFIG["ollama_keep_alive"],
            },
            timeout=CONFIG["ollama_timeout_s"],
        )
        resp.raise_for_status()
        print("[INFO] Modelo listo en memoria.")
    except requests.RequestException as exc:
        print(f"[AVISO] No se pudo precalentar el modelo ({exc}); "
              "el primer mensaje puede tardar mas de lo normal.")



# ESQUEMA JSON FORZADO (grammar-constrained decoding via Ollama)
IRIS_JSON_SCHEMA = {
    "type": "object",
    "properties": {
        "emotion1_name": {"type": "string"},
        "emotion1_intensity": {
            "type": "string",
            "enum": ["low", "medium", "high", "veryhigh"],
        },
        "emotion2_name": {"type": "string"},
        "emotion2_intensity": {
            "type": "string",
            "enum": ["low", "medium", "high", "veryhigh", ""],
        },
        "effect": {
            "type": "string",
            "enum": ["solid", "fade", "pulse", "breathe", "blink", "rainbow"],
        },
        "blink_count": {"type": "integer", "minimum": 0, "maximum": 10},
        "speed": {"type": "string", "enum": ["slow", "medium", "fast"]},
        "r": {"type": "integer", "minimum": 0, "maximum": 255},
        "g": {"type": "integer", "minimum": 0, "maximum": 255},
        "b": {"type": "integer", "minimum": 0, "maximum": 255},
    },
    "required": [
        "emotion1_name", "emotion1_intensity",
        "emotion2_name", "emotion2_intensity",
        "effect", "blink_count", "speed", "r", "g", "b",
    ],
}


# PARSEO DE LA RESPUESTA JSON DE IRIS
JSON_OBJECT_RE = re.compile(r"\{.*\}", re.DOTALL)


class IrisFormatError(ValueError):
    pass


def parse_iris_line(raw: str) -> dict:
    raw = raw.strip()
    match = JSON_OBJECT_RE.search(raw)
    if not match:
        raise IrisFormatError(f"No se encontro un objeto JSON en la respuesta: {raw!r}")

    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError as exc:
        raise IrisFormatError(f"JSON invalido ({exc}): {raw!r}") from exc

    required = [
        "emotion1_name", "emotion1_intensity", "emotion2_name",
        "effect", "speed", "r", "g", "b",
    ]
    missing = [k for k in required if k not in data]
    if missing:
        raise IrisFormatError(f"Faltan campos en el JSON: {missing}")

    emotion1_name = str(data["emotion1_name"]).strip().lower()
    if not emotion1_name:
        raise IrisFormatError("emotion1_name llego vacio")
    emotion1 = {
        "name": emotion1_name,
        "intensity": str(data["emotion1_intensity"]).strip().lower(),
    }

    emotion2 = None
    emotion2_name = str(data.get("emotion2_name", "")).strip().lower()
    if emotion2_name:
        intensity2 = str(data.get("emotion2_intensity", "") or "medium").strip().lower()
        emotion2 = {"name": emotion2_name, "intensity": intensity2 or "medium"}

    effect = str(data["effect"]).strip().lower()
    if effect == "blink":
        try:
            blink_count = int(data.get("blink_count", 1))
        except (TypeError, ValueError):
            blink_count = 1
        blink_count = max(1, min(10, blink_count))
        effect_raw = f"blink:{blink_count}"
    else:
        effect_raw = effect

    speed = str(data["speed"]).strip().lower()

    try:
        rgb_from_model = (
            min(255, max(0, int(data["r"]))),
            min(255, max(0, int(data["g"]))),
            min(255, max(0, int(data["b"]))),
        )
    except (TypeError, ValueError) as exc:
        raise IrisFormatError(f"Valores de rgb invalidos: {exc}") from exc

    return {
        "emotion1": emotion1,
        "emotion2": emotion2,
        "effect_raw": effect_raw,
        "speed": speed,
        "rgb_from_model": rgb_from_model,
        "raw_line": raw,
    }


def split_effect(effect_raw: str) -> tuple[str, int]:
    effect_raw = effect_raw.strip().lower()
    if effect_raw.startswith("blink"):
        m = re.match(r"blink:?(\d+)?", effect_raw)
        n = int(m.group(1)) if m and m.group(1) else 1
        return "blink", n
    return effect_raw, 0


# RESOLUCION CONTRA emotions.json / emotions-descriptions.json
def get_or_register_emotion(
    name: str,
    proposed_rgb: tuple[int, int, int],
    proposed_effect: str,
    proposed_speed: str,
    proposed_intensity: str,
    emotions_data: dict,
    descriptions_data: dict,
) -> tuple[dict, bool]:
    emotions = emotions_data["emotions"]
    is_new = name not in emotions

    if is_new:
        valid_speeds = set(CONFIG_SPEEDS_KEYS)
        speed = proposed_speed if proposed_speed in valid_speeds else "medium"
        entry = {
            "rgb": list(proposed_rgb),
            "effect": proposed_effect,
            "speed": speed,
            "intensity_default": proposed_intensity,
            "origin": "learned",
        }
        emotions[name] = entry
        print(f"[APRENDIDA] Nueva emocion registrada: '{name}' -> {entry}")

        descriptions = descriptions_data["descriptions"]
        if name not in descriptions:
            descriptions[name] = {
                "descripcion": (
                    "Emocion aprendida automaticamente a partir de una "
                    "respuesta de Iris; descripcion pendiente de revision."
                ),
                "origin": "learned",
            }

    return emotions[name], is_new


def scale_intensity(rgb: tuple[int, int, int], intensity_key: str, intensity_levels: dict) -> tuple[int, int, int]:
    factor = intensity_levels.get(intensity_key, 1.0)
    return tuple(int(round(min(255, max(0, c)) * factor)) for c in rgb)


def resolve_gesture(parsed: dict, emotions_data: dict, descriptions_data: dict) -> dict:
    intensity_levels = emotions_data["intensity_levels"]
    speeds = emotions_data["speeds"]

    any_learned = False

    e1 = parsed["emotion1"]
    entry1, learned1 = get_or_register_emotion(
        e1["name"], parsed["rgb_from_model"], parsed["effect_raw"],
        parsed["speed"], e1["intensity"], emotions_data, descriptions_data,
    )
    any_learned = any_learned or learned1

    rgb1 = tuple(entry1["rgb"])
    effect_final = entry1["effect"]
    intensity1 = e1["intensity"] if e1["intensity"] in intensity_levels else entry1["intensity_default"]
    rgb1 = scale_intensity(rgb1, intensity1, intensity_levels)

    rgb2 = None
    intensity2 = None
    if parsed["emotion2"] is not None:
        e2 = parsed["emotion2"]
        entry2, learned2 = get_or_register_emotion(
            e2["name"], parsed["rgb_from_model"], parsed["effect_raw"],
            parsed["speed"], e2["intensity"], emotions_data, descriptions_data,
        )
        any_learned = any_learned or learned2
        intensity2 = e2["intensity"] if e2["intensity"] in intensity_levels else entry2["intensity_default"]
        rgb2 = scale_intensity(tuple(entry2["rgb"]), intensity2, intensity_levels)

    speed_key = parsed["speed"] if parsed["speed"] in speeds else "medium"
    speed_ms = speeds[speed_key]

    effect_type, effect_param = split_effect(effect_final)

    if rgb2 is None:
        leds = [rgb1, rgb1, rgb1]
    else:
        leds = [rgb1, rgb1, rgb2]

    return {
        "leds": leds,
        "effect_type": effect_type,
        "effect_param": effect_param,
        "speed_ms": speed_ms,
        "any_learned": any_learned,
        "debug": {
            "emotion1": e1["name"],
            "intensity1": intensity1,
            "emotion2": parsed["emotion2"]["name"] if parsed["emotion2"] else None,
            "intensity2": intensity2,
            "effect": effect_final,
            "speed_key": speed_key,
        },
    }


def build_named_emotion_gesture(
    emotions_data: dict, name: str, debug_label: Optional[str] = None
) -> dict:
    """Arma un gesto directamente desde una entrada fija de emotions.json
    (sin pasar por el modelo), para estados propios del sistema como
    "pensando" o "error"."""
    entry = emotions_data["emotions"][name]
    speeds = emotions_data["speeds"]
    rgb = tuple(entry["rgb"])
    speed_ms = speeds.get(entry["speed"], speeds["medium"])
    effect_type, effect_param = split_effect(entry["effect"])
    return {
        "leds": [rgb, rgb, rgb],
        "effect_type": effect_type,
        "effect_param": effect_param,
        "speed_ms": speed_ms,
        "any_learned": False,
        "debug": {
            "emotion1": debug_label or name,
            "intensity1": entry["intensity_default"],
            "emotion2": None,
            "intensity2": None,
            "effect": entry["effect"],
            "speed_key": entry["speed"],
        },
    }


def fallback_error_gesture(emotions_data: dict) -> dict:
    return build_named_emotion_gesture(emotions_data, "error")


def thinking_gesture(emotions_data: dict) -> dict:
    return build_named_emotion_gesture(emotions_data, "thinking")


def idle_gesture(emotions_data: dict) -> dict:
    return build_named_emotion_gesture(emotions_data, emotions_data.get("default_emotion", "idle"))



# PROTOCOLO SERIAL
# HOLD en vez de CMD: mismo gesto, pero le dice al Arduino que suspenda
# su timeout de inactividad (se usa para el estado "pensando").

def build_serial_frame(gesture: dict, hold: bool = False) -> str:
    command = "HOLD" if hold else "CMD"
    effect_type = gesture["effect_type"].upper()
    speed_ms = gesture["speed_ms"]
    param = gesture["effect_param"]
    leds_str = "|".join(f"{r},{g},{b}" for (r, g, b) in gesture["leds"])
    return f"{command}|{effect_type}|{speed_ms}|{param}|{leds_str}\n"


class ArduinoBridge:
    """Envoltorio chico sobre pyserial con reconexion simple."""

    def __init__(self, port: str, baud: int, enabled: bool = True):
        self.port = port
        self.baud = baud
        self.enabled = enabled
        self.ser: Optional["serial.Serial"] = None
        if self.enabled:
            self._connect()

    def _connect(self) -> None:
        if serial is None:
            raise RuntimeError(
                "pyserial no esta instalado. Instala con: pip install pyserial"
            )
        print(f"[INFO] Abriendo puerto serial {self.port} @ {self.baud} baudios...")
        self.ser = serial.Serial(self.port, self.baud, timeout=2)
        time.sleep(CONFIG["serial_reset_wait_s"])
        print("[INFO] Puerto serial listo.")

    def send(self, frame: str) -> None:
        if not self.enabled:
            print(f"[SIMULADO -> Arduino] {frame.strip()}")
            return
        try:
            assert self.ser is not None
            self.ser.write(frame.encode("utf-8"))
        except (serial.SerialException, OSError) as exc:
            print(f"[ERROR] Fallo el envio por serial ({exc}); reintentando conexion...")
            try:
                self._connect()
                self.ser.write(frame.encode("utf-8"))
            except Exception as exc2:
                print(f"[ERROR] No se pudo reconectar al Arduino: {exc2}")

    def close(self) -> None:
        if self.enabled and self.ser is not None:
            self.ser.close()


MAX_FORMAT_RETRIES = 2


def build_correction_prompt(original_user_text: str, bad_response: str) -> str:
    return (
        "Tu respuesta anterior no fue un JSON valido segun el contrato:\n"
        f"{bad_response}\n\n"
        "Recuerda: SOLO un objeto JSON, sin texto antes ni despues, con las "
        "claves emotion1_name, emotion1_intensity, emotion2_name, "
        "emotion2_intensity, effect, blink_count, speed, r, g, b. "
        f"Vuelv a responder a esto respetando el contrato JSON al pie de la "
        f"letra: {original_user_text}"
    )


# CLIENTE DE OLLAMA
def ask_iris(prompt: str, history: Optional[deque] = None) -> str:
    messages = list(history) if history else []
    messages.append({"role": "user", "content": prompt})

    payload = {
        "model": CONFIG["ollama_model"],
        "messages": messages,
        "stream": False,
        "keep_alive": CONFIG["ollama_keep_alive"],
        "format": IRIS_JSON_SCHEMA,
    }
    resp = requests.post(
        CONFIG["ollama_url"], json=payload, timeout=CONFIG["ollama_timeout_s"]
    )
    resp.raise_for_status()
    data = resp.json()
    return data["message"]["content"]


def process_message(
    user_text: str,
    emotions_data: dict,
    descriptions_data: dict,
    conversation_history: deque,
    bridge: "ArduinoBridge",
    rebuild_on_learn: bool = True,
) -> dict:
    """Ejecuta un turno completo de la conversacion:

    1. Manda el gesto de "pensando" al Arduino (HOLD) para que se prenda
       de inmediato, sin esperar a que Ollama responda.
    2. Le pregunta a Iris, con reintentos si el JSON no viene bien formado.
    3. Resuelve el gesto final contra emotions.json (reescribiendo
       rgb/efecto segun corresponda, registrando emociones nuevas).
    4. Si aprendio algo nuevo, persiste los JSON y regenera+reconstruye
       el Modelfile.
    5. Manda el gesto final al Arduino.

    Devuelve un dict con todo lo que un caller (consola o servidor web)
    necesita para mostrarle algo al usuario.
    """
    thinking = thinking_gesture(emotions_data)
    bridge.send(build_serial_frame(thinking, hold=True))

    gesture = None
    attempt_text = user_text
    raw_response = None
    contact_error = None

    for attempt in range(MAX_FORMAT_RETRIES + 1):
        try:
            raw_response = ask_iris(attempt_text, conversation_history)
        except requests.RequestException as exc:
            contact_error = str(exc)
            break

        try:
            parsed = parse_iris_line(raw_response)
            gesture = resolve_gesture(parsed, emotions_data, descriptions_data)
            break
        except IrisFormatError as exc:
            attempt_text = build_correction_prompt(user_text, raw_response.strip())

    if contact_error is not None:
        return {
            "ok": False,
            "error": f"No se pudo contactar a Ollama: {contact_error}",
            "gesture": None,
            "raw_response": None,
            "format_failed": False,
        }

    conversation_history.append({"role": "user", "content": user_text})
    conversation_history.append({"role": "assistant", "content": raw_response.strip()})

    format_failed = gesture is None
    if format_failed:
        gesture = fallback_error_gesture(emotions_data)

    if gesture["any_learned"]:
        save_json_atomic(CONFIG["emotions_path"], emotions_data)
        save_json_atomic(CONFIG["descriptions_path"], descriptions_data)
        if rebuild_on_learn:
            generated = generate_modelfile(emotions_data, descriptions_data)
            rebuild_ollama_model(generated)
            warm_up_model()

    frame = build_serial_frame(gesture)
    bridge.send(frame)

    return {
        "ok": True,
        "error": None,
        "gesture": gesture,
        "raw_response": raw_response.strip(),
        "format_failed": format_failed,
    }