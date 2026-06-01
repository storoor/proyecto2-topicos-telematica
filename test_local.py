"""
test_local.py

Script de prueba completa en modo LOCAL.
Levanta 2 instancias de MonitorC en puertos diferentes
y luego arranca el sistema principal (MonitorS + ControllerASG).

Útil para verificar que todo funciona antes de subir a AWS.

Uso:
    python test_local.py
"""

import sys
import time
import subprocess
import signal
import os

PYTHON = sys.executable
PORTS = [50051, 50052]
procs = []


def start_monitor_c(port: int, instance_id: str):
    print(f"[test] Iniciando MonitorC en puerto {port} (id: {instance_id})")
    p = subprocess.Popen(
        [PYTHON, "-m", "monitor_server.monitor_c",
            "--port", str(port),
            "--instance-id", instance_id],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT
    )
    procs.append(p)
    return p


def stop_all():
    print("\n[test] Deteniendo todos los procesos...")
    for p in procs:
        try:
            p.terminate()
            p.wait(timeout=3)
        except Exception:
            p.kill()
    print("[test] Limpieza completa.")


def main():
    signal.signal(signal.SIGINT, lambda s, f: (stop_all(), sys.exit(0)))

    # 1. Arrancar MonitorC simulados
    for i, port in enumerate(PORTS):
        start_monitor_c(port, f"i-LOCAL-{i+1:04d}")

    print("[test] Esperando 2s para que los servidores gRPC arranquen...")
    time.sleep(2)

    # 2. Construir lista de instancias para el main
    instances_arg = [f"127.0.0.1:{p}" for p in PORTS]

    # 3. Lanzar sistema principal en modo local
    print("[test] Iniciando MonitorS + ControllerASG en modo local...")
    main_proc = subprocess.Popen(
        [PYTHON, "main.py",
            "--mode", "local",
            "--interval", "5",
            "--instances"] + instances_arg
    )
    procs.append(main_proc)

    try:
        main_proc.wait()
    except KeyboardInterrupt:
        stop_all()


if __name__ == "__main__":
    main()
