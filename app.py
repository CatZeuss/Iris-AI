#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
app.py
======

Interfaz web de Iris. Sirve el frontend (templates/index.html) y expone
dos endpoints que usan exactamente la misma logica que la consola
(iris-bridge.py), a traves de iris_core.py:

    GET  /api/emotions   -> paleta conocida + niveles de intensidad/velocidad
    POST /api/message    -> {"message": "..."} -> gesto resuelto para ese turno

El servidor mantiene un unico hilo de conversacion (un experimento, una
Iris). Si abres la pagina en varias pestañas a la vez van a compartir el
mismo historial y el mismo estado del Arduino, por diseño.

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

import argparse
import threading
from collections import deque

import requests
from flask import Flask, jsonify, render_template, request

import iris_core as core

app = Flask(__name__)


STATE_LOCK = threading.Lock()
STATE = {
    "emotions_data": None,
    "descriptions_data": None,
    "conversation_history": None,
    "bridge": None,
    "rebuild_on_learn": True,
}


def init_state(no_hardware: bool, no_rebuild: bool) -> None:
    emotions_data = core.load_json(core.CONFIG["emotions_path"])
    descriptions_data = core.load_json(core.CONFIG["descriptions_path"])
    core.init_speed_keys(emotions_data)

    if not no_rebuild:
        generated = core.generate_modelfile(emotions_data, descriptions_data)
        core.rebuild_ollama_model(generated)

    core.warm_up_model()

    bridge = core.ArduinoBridge(
        core.CONFIG["serial_port"], core.CONFIG["baud_rate"], enabled=not no_hardware
    )

    STATE["emotions_data"] = emotions_data
    STATE["descriptions_data"] = descriptions_data
    STATE["conversation_history"] = deque(maxlen=core.CONFIG["conversation_history_size"])
    STATE["bridge"] = bridge
    STATE["rebuild_on_learn"] = not no_rebuild


def gesture_to_api(gesture: dict) -> dict:
    """Aplana el gesto interno a algo comodo de consumir para el JS del
    frontend (colores ya con la intensidad aplicada, listos para pintar)."""
    debug = gesture["debug"]
    has_secondary = debug["emotion2"] is not None
    return {
        "emotion1": debug["emotion1"],
        "intensity1": debug["intensity1"],
        "emotion2": debug["emotion2"],
        "intensity2": debug["intensity2"],
        "effect": debug["effect"],
        "effect_type": gesture["effect_type"],
        "effect_param": gesture["effect_param"],
        "speed_key": debug["speed_key"],
        "speed_ms": gesture["speed_ms"],
        "rgb1": list(gesture["leds"][0]),
        "rgb2": list(gesture["leds"][2]) if has_secondary else None,
        "learned": gesture["any_learned"],
    }


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/emotions")
def api_emotions():
    """Le da al frontend todo lo que necesita para pintar sin tener que
    esperar a un mensaje: el estado idle inicial, el estado de pensando
    (para animar apenas se manda un mensaje) y la paleta completa
    conocida hasta ahora (util para depurar o mostrar una leyenda)."""
    with STATE_LOCK:
        emotions_data = STATE["emotions_data"]
        idle = gesture_to_api(core.idle_gesture(emotions_data))
        thinking = gesture_to_api(core.thinking_gesture(emotions_data))
        palette = {
            name: {
                "rgb": entry["rgb"],
                "effect": entry["effect"],
                "speed": entry["speed"],
                "intensity_default": entry["intensity_default"],
                "origin": entry["origin"],
            }
            for name, entry in emotions_data["emotions"].items()
        }
    return jsonify({
        "idle": idle,
        "thinking": thinking,
        "palette": palette,
        "intensity_levels": emotions_data["intensity_levels"],
        "speeds": emotions_data["speeds"],
    })


@app.route("/api/message", methods=["POST"])
def api_message():
    payload = request.get_json(silent=True) or {}
    user_text = str(payload.get("message", "")).strip()
    if not user_text:
        return jsonify({"ok": False, "error": "El mensaje llego vacio."}), 400

    with STATE_LOCK:
        try:
            result = core.process_message(
                user_text,
                STATE["emotions_data"],
                STATE["descriptions_data"],
                STATE["conversation_history"],
                STATE["bridge"],
                rebuild_on_learn=STATE["rebuild_on_learn"],
            )
        except requests.RequestException as exc:
            return jsonify({"ok": False, "error": f"No se pudo contactar a Ollama: {exc}"}), 502

    if not result["ok"]:
        return jsonify({"ok": False, "error": result["error"]}), 502

    return jsonify({
        "ok": True,
        "format_failed": result["format_failed"],
        "raw_response": result["raw_response"],
        "gesture": gesture_to_api(result["gesture"]),
    })


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--no-hardware", action="store_true",
                         help="No abre el puerto serial; solo simula el envio al Arduino.")
    parser.add_argument("--no-rebuild", action="store_true",
                         help="No corre `ollama create` al iniciar ni al aprender emociones nuevas.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=5000)
    args = parser.parse_args()

    init_state(no_hardware=args.no_hardware, no_rebuild=args.no_rebuild)

    try:
        app.run(host=args.host, port=args.port, threaded=True, debug=False)
    finally:
        bridge = STATE["bridge"]
        if bridge is not None:
            bridge.close()


if __name__ == "__main__":
    main()