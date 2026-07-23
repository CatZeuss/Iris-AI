#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
iris-bridge.py
==============

Consola interactiva para hablar con Iris desde la terminal.

Toda la logica real vive en iris_core.py, para que este script y la interfaz
web (app.py) usen exactamente el mismo comportamiento y nunca se
desincronicen entre si. Este archivo es solo el loop de entrada/salida
por consola.
"""

from __future__ import annotations

import argparse
from collections import deque

import requests

import iris_core as core


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--no-hardware", action="store_true",
        help="No abre el puerto serial; solo imprime lo que se mandaria.",
    )
    parser.add_argument(
        "--no-rebuild", action="store_true",
        help="No corre `ollama create` al iniciar ni al aprender emociones nuevas.",
    )
    args = parser.parse_args()

    emotions_data = core.load_json(core.CONFIG["emotions_path"])
    descriptions_data = core.load_json(core.CONFIG["descriptions_path"])
    core.init_speed_keys(emotions_data)

    if not args.no_rebuild:
        generated = core.generate_modelfile(emotions_data, descriptions_data)
        core.rebuild_ollama_model(generated)

    core.warm_up_model()

    bridge = core.ArduinoBridge(
        core.CONFIG["serial_port"], core.CONFIG["baud_rate"], enabled=not args.no_hardware
    )

    conversation_history: deque = deque(maxlen=core.CONFIG["conversation_history_size"])

    print("\nIris esta lista. Escribi un mensaje y presiona Enter (Ctrl+C para salir).\n")

    try:
        while True:
            try:
                user_text = input("Vos> ").strip()
            except EOFError:
                break
            if not user_text:
                continue

            result = core.process_message(
                user_text, emotions_data, descriptions_data,
                conversation_history, bridge, rebuild_on_learn=not args.no_rebuild,
            )

            if not result["ok"]:
                print(f"[ERROR] {result['error']}")
                continue

            print(f"Iris> {result['raw_response']}")
            if result["format_failed"]:
                print("[ERROR] Iris no logro formatear su respuesta tras "
                      "varios intentos; se muestra un gesto de error.")

            gesture = result["gesture"]
            print(f"[DEBUG] {gesture['debug']} | leds={gesture['leds']}")

    except KeyboardInterrupt:
        print("\n[INFO] Cerrando...")
    finally:
        bridge.close()


if __name__ == "__main__":
    main()