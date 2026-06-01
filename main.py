"""
main.py

Punto de entrada de la instancia principal.
Lanza MonitorS y ControllerASG como procesos separados
compartiendo estado via multiprocessing.Manager.

Uso en modo LOCAL (simulación sin AWS):
    python main.py --mode local --instances 127.0.0.1:50051 127.0.0.1:50052

Uso en modo AWS (producción):
    python main.py --mode aws
"""

import sys
import json
import socket
import logging
import argparse
import threading
from multiprocessing import Manager

from shared.state import create_shared_state, add_instance
from monitor_client.monitor_s import MonitorS
from controller.controller_asg import ControllerASG

logging.basicConfig(
    level=logging.INFO,
    format="[Main] %(asctime)s %(levelname)s — %(message)s",
    datefmt="%H:%M:%S"
)
log = logging.getLogger(__name__)


def get_local_ip() -> str:
    """
    Obtiene la IP privada de la máquina actual.
    En AWS EC2 usa el servicio de metadatos (más confiable con múltiples interfaces).
    En local usa un socket UDP como fallback.
    """
    # Intentar metadatos de EC2 primero
    try:
        import urllib.request
        url = "http://169.254.169.254/latest/meta-data/local-ipv4"
        with urllib.request.urlopen(url, timeout=2) as r:
            return r.read().decode().strip()
    except Exception:
        pass
    # Fallback: socket UDP (funciona en local y en EC2 con una sola interfaz)
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


def run_monitor_s(shared_state, interval):
    """Función target del hilo MonitorS."""
    monitor = MonitorS(shared_state, interval=interval)
    monitor.run()


def run_controller_asg(shared_state, config, monitor_s_ip):
    """Función target del hilo ControllerASG."""
    controller = ControllerASG(shared_state, config, monitor_s_ip)
    controller.run()


def main():
    parser = argparse.ArgumentParser(description="Instancia principal — MonitorS + ControllerASG")
    parser.add_argument(
        "--mode",
        choices=["local", "aws"],
        default="local",
        help="'local' para simular sin AWS, 'aws' para producción"
    )
    parser.add_argument(
        "--instances",
        nargs="*",
        default=[],
        help="En modo local: lista de ip:puerto de AppInstances ya corriendo. Ej: 127.0.0.1:50051"
    )
    parser.add_argument(
        "--config",
        default="config/config.json",
        help="Ruta al archivo de configuración"
    )
    parser.add_argument(
        "--interval",
        type=int,
        default=5,
        help="Intervalo de sondeo del MonitorS en segundos"
    )
    args = parser.parse_args()

    # Cargar configuración
    with open(args.config) as f:
        config = json.load(f)

    # Determinar IP del MonitorS
    if config.get("monitor_s_ip") == "AUTO" or not config.get("monitor_s_ip"):
        monitor_s_ip = get_local_ip()
    else:
        monitor_s_ip = config["monitor_s_ip"]

    log.info(f"Modo: {args.mode.upper()}")
    log.info(f"IP del MonitorS: {monitor_s_ip}")

    if args.mode == "local":
        log.info("Modo LOCAL — ControllerASG no creará instancias EC2 reales.")
        log.info("Instancias a monitorear: " + (str(args.instances) if args.instances else "ninguna aún"))

    with Manager() as manager:
        shared_state = create_shared_state(manager)

        # Registrar instancias pre-existentes (modo local o descubrimiento inicial)
        for inst_str in args.instances:
            parts = inst_str.split(":")
            ip = parts[0]
            port = int(parts[1]) if len(parts) > 1 else config.get("grpc_port", 50051)
            add_instance(shared_state, ip=ip, port=port)
            log.info(f"Instancia pre-registrada: {ip}:{port}")

        # En modo local, el ControllerASG solo imprime decisiones sin llamar a boto3
        if args.mode == "local":
            config["_local_mode"] = True

        # Usar threads (compatibles con Windows y Linux)
        t_monitor = threading.Thread(
            target=run_monitor_s,
            args=(shared_state, args.interval),
            name="MonitorS",
            daemon=True
        )
        t_controller = threading.Thread(
            target=run_controller_asg,
            args=(shared_state, config, monitor_s_ip),
            name="ControllerASG",
            daemon=True
        )

        log.info("Iniciando hilos MonitorS y ControllerASG...")
        t_monitor.start()
        t_controller.start()

        log.info("Sistema en funcionamiento. Ctrl+C para detener.\n")

        try:
            # Mantener el main vivo mientras los daemon threads corren
            while t_monitor.is_alive() and t_controller.is_alive():
                t_monitor.join(timeout=1)
        except KeyboardInterrupt:
            log.info("\nSeñal de interrupción recibida. Deteniendo...")
            log.info("Sistema detenido.")
            sys.exit(0)


if __name__ == "__main__":
    main()
