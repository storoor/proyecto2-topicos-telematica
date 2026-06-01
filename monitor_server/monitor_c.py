"""
monitor_server/monitor_c.py

Proceso MonitorC — corre en cada AppInstance.
Expone una API gRPC que el MonitorS puede consultar periódicamente.

Uso:
    python -m monitor_server.monitor_c --port 50051 --instance-id i-LOCAL-1

En AWS, el instance_id se lee automáticamente desde los metadatos de EC2.
"""

import sys
import os
import math
import time
import random
import argparse
import logging
import threading
import grpc
from concurrent import futures

# Ajustar el path para importar desde proto/
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from proto import monitor_pb2, monitor_pb2_grpc

logging.basicConfig(
    level=logging.INFO,
    format="[MonitorC] %(asctime)s %(levelname)s — %(message)s",
    datefmt="%H:%M:%S"
)
log = logging.getLogger(__name__)


def get_ec2_instance_id() -> str:
    """
    Intenta leer el instance_id desde los metadatos de EC2.
    Si falla (entorno local), retorna un ID simulado.
    """
    try:
        import urllib.request
        url = "http://169.254.169.254/latest/meta-data/instance-id"
        with urllib.request.urlopen(url, timeout=2) as r:
            return r.read().decode()
    except Exception:
        return f"i-LOCAL-{random.randint(1000, 9999)}"


class LoadSimulator:
    """
    Simula una carga de CPU que varía gradualmente usando
    una función sinusoidal con ruido pequeño.
    Garantiza que no haya saltos bruscos entre muestras.
    """

    def __init__(self, initial_load: float = 40.0):
        self._load = initial_load
        self._t = 0
        self._lock = threading.Lock()

    def tick(self) -> float:
        """Avanza un paso en la simulación y retorna la nueva carga."""
        with self._lock:
            self._t += 1
            # Onda base: oscila entre 10 y 90 con periodo ~3 minutos
            base = 50 + 40 * math.sin(self._t * (2 * math.pi / 360))
            # Ruido suave: máximo ±5%
            noise = random.gauss(0, 2)
            # Limitar cambio máximo por tick: ±3 puntos
            target = max(0.0, min(100.0, base + noise))
            delta = target - self._load
            delta = max(-3.0, min(3.0, delta))
            self._load = round(self._load + delta, 2)
            return self._load

    @property
    def current(self) -> float:
        with self._lock:
            return self._load


class MonitorCServicer(monitor_pb2_grpc.MonitorServiceServicer):

    def __init__(self, instance_id: str):
        self.instance_id = instance_id
        self.simulator = LoadSimulator(initial_load=random.uniform(20, 60))
        self.registered_to = None   # IP del MonitorS que se registró
        # Hilo que actualiza la carga cada segundo (independiente de las consultas)
        self._ticker = threading.Thread(target=self._tick_loop, daemon=True)
        self._ticker.start()
        log.info(f"MonitorC iniciado. Instance ID: {self.instance_id}")

    def _tick_loop(self):
        while True:
            load = self.simulator.tick()
            time.sleep(1)

    def Ping(self, request, context):
        log.debug("Ping recibido → Pong")
        return monitor_pb2.PongResponse(alive=True)

    def GetMetrics(self, request, context):
        load = self.simulator.current
        log.info(f"GetMetrics → carga actual: {load:.1f}%")
        return monitor_pb2.MetricsResponse(
            cpu_load=load,
            instance_id=self.instance_id
        )

    def Register(self, request, context):
        self.registered_to = f"{request.monitor_s_ip}:{request.port}"
        log.info(f"Registrado en MonitorS: {self.registered_to}")
        return monitor_pb2.RegisterResponse(
            success=True,
            message=f"Instancia {self.instance_id} registrada correctamente"
        )

    def Deregister(self, request, context):
        log.info(f"Desregistro solicitado por MonitorS para instancia {request.instance_id}")
        self.registered_to = None
        return monitor_pb2.DeregisterResponse(
            success=True,
            message=f"Instancia {self.instance_id} desregistrada"
        )


def serve(port: int, instance_id: str):
    server = grpc.server(futures.ThreadPoolExecutor(max_workers=10))
    monitor_pb2_grpc.add_MonitorServiceServicer_to_server(
        MonitorCServicer(instance_id), server
    )
    server.add_insecure_port(f"[::]:{port}")
    server.start()
    log.info(f"Servidor gRPC escuchando en puerto {port}")
    try:
        server.wait_for_termination()
    except KeyboardInterrupt:
        log.info("MonitorC detenido.")
        server.stop(0)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="MonitorC — agente en AppInstance")
    parser.add_argument("--port", type=int, default=50051, help="Puerto gRPC")
    parser.add_argument("--instance-id", type=str, default=None, help="ID de instancia (opcional)")
    args = parser.parse_args()

    iid = args.instance_id or get_ec2_instance_id()
    serve(args.port, iid)
