"""
monitor_client/monitor_s.py

Proceso MonitorS — corre en la instancia principal junto al ControllerASG.
Sondea periódicamente cada AppInstance via gRPC (Ping + GetMetrics)
y escribe los resultados en el estado compartido.
"""

import sys
import os
import time
import logging
import grpc

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from proto import monitor_pb2, monitor_pb2_grpc
from shared.state import update_instance, get_average_load

logging.basicConfig(
    level=logging.INFO,
    format="[MonitorS] %(asctime)s %(levelname)s — %(message)s",
    datefmt="%H:%M:%S"
)
log = logging.getLogger(__name__)

GRPC_TIMEOUT = 3   # segundos máximo de espera por respuesta


def poll_instance(ip: str, port: int = 50051) -> dict:
    """
    Consulta el estado de una AppInstance via gRPC.
    Retorna un dict con: alive, load, instance_id.
    Si la instancia no responde, retorna alive=False.
    """
    addr = f"{ip}:{port}"
    try:
        with grpc.insecure_channel(addr) as channel:
            stub = monitor_pb2_grpc.MonitorServiceStub(channel)

            # 1. Heartbeat
            pong = stub.Ping(
                monitor_pb2.PingRequest(),
                timeout=GRPC_TIMEOUT
            )

            if not pong.alive:
                return {"alive": False, "load": None, "instance_id": None}

            # 2. Métricas
            metrics = stub.GetMetrics(
                monitor_pb2.MetricsRequest(),
                timeout=GRPC_TIMEOUT
            )

            return {
                "alive": True,
                "load": round(metrics.cpu_load, 2),
                "instance_id": metrics.instance_id
            }

    except grpc.RpcError as e:
        log.warning(f"Sin respuesta de {addr} → {e.code()}")
        return {"alive": False, "load": None, "instance_id": None}
    except Exception as e:
        log.error(f"Error inesperado consultando {addr}: {e}")
        return {"alive": False, "load": None, "instance_id": None}


def register_in_instance(ip: str, port: int, monitor_s_ip: str, monitor_s_port: int = 8080):
    """
    Llama a Register en una AppInstance para que sepa a qué MonitorS reportar.
    """
    addr = f"{ip}:{port}"
    try:
        with grpc.insecure_channel(addr) as channel:
            stub = monitor_pb2_grpc.MonitorServiceStub(channel)
            resp = stub.Register(
                monitor_pb2.RegisterRequest(
                    monitor_s_ip=monitor_s_ip,
                    port=monitor_s_port
                ),
                timeout=GRPC_TIMEOUT
            )
            if resp.success:
                log.info(f"Registro exitoso en {addr}: {resp.message}")
            return resp.success
    except grpc.RpcError as e:
        log.warning(f"No se pudo registrar en {addr}: {e.code()}")
        return False


def deregister_from_instance(ip: str, port: int, instance_id: str):
    """
    Llama a Deregister antes de destruir una instancia.
    """
    addr = f"{ip}:{port}"
    try:
        with grpc.insecure_channel(addr) as channel:
            stub = monitor_pb2_grpc.MonitorServiceStub(channel)
            resp = stub.Deregister(
                monitor_pb2.DeregisterRequest(instance_id=instance_id),
                timeout=GRPC_TIMEOUT
            )
            return resp.success
    except grpc.RpcError:
        return False


class MonitorS:
    """
    Proceso principal de monitoreo.
    Corre en un loop infinito sondeando todas las instancias registradas
    en el estado compartido.
    """

    def __init__(self, shared_state: dict, interval: int = 5):
        """
        Args:
            shared_state: dict compartido con ControllerASG
            interval: segundos entre rondas de sondeo
        """
        self.state = shared_state
        self.interval = interval
        log.info(f"MonitorS iniciado. Intervalo de sondeo: {interval}s")

    def _print_status(self):
        """Imprime un resumen del estado actual de todas las instancias."""
        instances = list(self.state["instances"])
        alive = [i for i in instances if i.get("alive")]
        avg = get_average_load(self.state)

        print("\n" + "─" * 55)
        print(f"  Instancias totales : {len(instances)}")
        print(f"  Instancias vivas   : {len(alive)}")
        print(f"  Carga promedio     : {avg:.1f}%")
        print("─" * 55)
        for inst in instances:
            status = "✓ VIVA" if inst.get("alive") else "✗ CAÍDA"
            load = f"{inst['load']:.1f}%" if inst.get("load") is not None else "N/A"
            iid = inst.get("instance_id") or "desconocido"
            print(f"  [{status}] {inst['ip']:15s}  carga: {load:6s}  id: {iid}")
        print("─" * 55 + "\n")

    def run(self):
        """Loop principal de monitoreo."""
        while True:
            instances = list(self.state["instances"])

            if not instances:
                log.info("Sin instancias registradas aún. Esperando...")
            else:
                for inst in instances:
                    ip = inst["ip"]
                    port = inst.get("port", 50051)
                    result = poll_instance(ip, port)
                    update_instance(self.state, ip, **result)

                self._print_status()

            time.sleep(self.interval)
