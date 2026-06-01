"""
controller/controller_asg.py

ControllerASG — corre en la instancia principal junto al MonitorS.
Lee el estado compartido y decide cuándo escalar hacia arriba o abajo
creando/destruyendo instancias EC2 vía AWS SDK (boto3).
"""

import sys
import os
import time
import logging
import boto3
from botocore.exceptions import ClientError

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from shared.state import (
    get_alive_instances,
    get_average_load,
    add_instance,
    remove_instance,
    update_instance,
    cleanup_zombie_instances
)
from monitor_client.monitor_s import register_in_instance, deregister_from_instance

logging.basicConfig(
    level=logging.INFO,
    format="[ControllerASG] %(asctime)s %(levelname)s — %(message)s",
    datefmt="%H:%M:%S"
)
log = logging.getLogger(__name__)


class ControllerASG:
    """
    Controlador de Auto Scaling Group sobre instancias EC2.

    Políticas:
      - Scale UP:   carga promedio > scale_up_threshold  Y instancias < max_instances
      - Scale DOWN: carga promedio < scale_down_threshold Y instancias > min_instances
    """

    def __init__(self, shared_state: dict, config: dict, monitor_s_ip: str):
        """
        Args:
            shared_state:   dict compartido con MonitorS
            config:         parámetros leídos de config/config.json
            monitor_s_ip:   IP del MonitorS para enviarla al registrar nuevas instancias
        """
        self.state = shared_state
        self.cfg = config
        self.monitor_s_ip = monitor_s_ip

        self.min_instances = config["min_instances"]          # mínimo 2
        self.max_instances = config["max_instances"]          # máximo 5
        self.scale_up_threshold = config["scale_up_threshold"]     # ej: 70%
        self.scale_down_threshold = config["scale_down_threshold"] # ej: 30%
        self.check_interval = config.get("check_interval", 30)    # segundos

        # Cooldown: evita escalar varias veces seguidas
        self._last_scale_time = 0
        self._cooldown = config.get("cooldown_seconds", 60)

        # Cliente EC2 — solo si no estamos en modo local
        self._local_mode = config.get("_local_mode", False)
        if not self._local_mode:
            self.ec2 = boto3.client(
                "ec2",
                region_name=config.get("region", "us-east-1")
            )
        else:
            self.ec2 = None
            log.info("Modo LOCAL — boto3 deshabilitado. Las decisiones de escalado se simularán.")

        log.info(
            f"ControllerASG iniciado. "
            f"min={self.min_instances} max={self.max_instances} "
            f"↑>{self.scale_up_threshold}% ↓<{self.scale_down_threshold}%"
        )

    # ─────────────────────────────────────────────
    # AWS helpers
    # ─────────────────────────────────────────────

    def _get_userdata_script(self) -> str:
        """
        Script que se ejecuta al arrancar una nueva instancia EC2.
        Inicia MonitorC automáticamente.
        El MonitorS IP se inyecta aquí para que MonitorC sepa a quién reportar.
        """
        return f"""#!/bin/bash
set -e
# Esperar a que la red esté disponible
sleep 10
cd /home/ubuntu/proyecto2
source venv/bin/activate
nohup python -m monitor_server.monitor_c \
    --port {self.cfg.get('grpc_port', 50051)} \
    >> /var/log/monitor_c.log 2>&1 &
"""

    def _wait_for_running(self, instance_id: str, timeout: int = 120) -> str:
        """
        Espera a que una instancia EC2 esté en estado 'running'
        y retorna su IP privada.
        """
        log.info(f"Esperando que {instance_id} esté en estado running...")
        waiter = self.ec2.get_waiter("instance_running")
        waiter.wait(
            InstanceIds=[instance_id],
            WaiterConfig={"Delay": 5, "MaxAttempts": timeout // 5}
        )
        resp = self.ec2.describe_instances(InstanceIds=[instance_id])
        inst = resp["Reservations"][0]["Instances"][0]
        ip = inst.get("PrivateIpAddress") or inst.get("PublicIpAddress")
        log.info(f"Instancia {instance_id} corriendo en {ip}")
        return ip

    # ─────────────────────────────────────────────
    # Políticas de escalamiento
    # ─────────────────────────────────────────────

    def _in_cooldown(self) -> bool:
        elapsed = time.time() - self._last_scale_time
        if elapsed < self._cooldown:
            remaining = int(self._cooldown - elapsed)
            log.info(f"En cooldown. {remaining}s restantes.")
            return True
        return False

    def scale_up(self):
        """Crea una nueva instancia EC2 desde la AMI personalizada."""
        if self._local_mode:
            log.info("[LOCAL] Decisión: SCALE UP (simulado, sin llamada a AWS)")
            return
        alive = get_alive_instances(self.state)
        total = len(list(self.state["instances"]))

        if total >= self.max_instances:
            log.warning(f"Ya en máximo de instancias ({self.max_instances}). No se escala.")
            return

        log.info(f"⬆  SCALE UP — creando nueva instancia (actual: {total})")

        try:
            resp = self.ec2.run_instances(
                ImageId=self.cfg["ami_id"],
                InstanceType="t2.micro",
                MinCount=1,
                MaxCount=1,
                KeyName=self.cfg["key_name"],
                SecurityGroupIds=[self.cfg["security_group_id"]],
                SubnetId=self.cfg["subnet_id"],
                UserData=self._get_userdata_script(),
                TagSpecifications=[{
                    "ResourceType": "instance",
                    "Tags": [{"Key": "Name", "Value": "ASG-AppInstance"}]
                }]
            )

            new_id = resp["Instances"][0]["InstanceId"]
            log.info(f"Instancia creada: {new_id}. Esperando que arranque...")

            # Esperar a que esté running y obtener su IP
            ip = self._wait_for_running(new_id)

            # Registrarla en el estado compartido
            add_instance(self.state, ip=ip, instance_id=new_id,
                         port=self.cfg.get("grpc_port", 50051))

            # Dar unos segundos para que MonitorC arranque via UserData
            time.sleep(15)

            # Registrar MonitorS en la nueva instancia
            register_in_instance(
                ip=ip,
                port=self.cfg.get("grpc_port", 50051),
                monitor_s_ip=self.monitor_s_ip
            )

            self._last_scale_time = time.time()
            log.info(f"✓ Scale UP completado. Nueva instancia: {new_id} ({ip})")

        except ClientError as e:
            log.error(f"Error de AWS al crear instancia: {e}")

    def scale_down(self):
        """Destruye la instancia viva con menor carga."""
        if self._local_mode:
            log.info("[LOCAL] Decisión: SCALE DOWN (simulado, sin llamada a AWS)")
            return
        alive = get_alive_instances(self.state)

        if len(alive) <= self.min_instances:
            log.warning(f"Ya en mínimo de instancias ({self.min_instances}). No se escala.")
            return

        # Elegir la instancia con menor carga (candidata a destruirse)
        target = min(alive, key=lambda i: i.get("load") or 0)
        instance_id = target.get("instance_id")
        ip = target.get("ip")

        if not instance_id:
            log.warning("Instancia sin ID conocido, no se puede destruir.")
            return

        log.info(f"⬇  SCALE DOWN — destruyendo {instance_id} ({ip}) carga: {target['load']:.1f}%")

        try:
            # Desregistrar antes de destruir
            deregister_from_instance(ip, target.get("port", 50051), instance_id)

            self.ec2.terminate_instances(InstanceIds=[instance_id])
            remove_instance(self.state, instance_id)

            self._last_scale_time = time.time()
            log.info(f"✓ Scale DOWN completado. Instancia {instance_id} terminada.")

        except ClientError as e:
            log.error(f"Error de AWS al destruir instancia: {e}")

    # ─────────────────────────────────────────────
    # Loop principal
    # ─────────────────────────────────────────────

    def _ensure_min_instances(self):
        """Al arrancar, garantiza que haya al menos min_instances corriendo."""
        if self._local_mode:
            log.info("[LOCAL] _ensure_min_instances omitido en modo local.")
            return
        total = len(list(self.state["instances"]))
        while total < self.min_instances:
            log.info(f"Instancias actuales ({total}) < mínimo ({self.min_instances}). Creando...")
            self.scale_up()
            total = len(list(self.state["instances"]))
            time.sleep(5)

    def run(self):
        """Loop principal del ControllerASG."""
        # Esperar un poco para que MonitorS registre el estado inicial
        time.sleep(10)
        self._ensure_min_instances()

        while True:
            avg = get_average_load(self.state)
            alive_count = len(get_alive_instances(self.state))
            log.info(f"Estado: {alive_count} instancias vivas, carga promedio: {avg:.1f}%")

            # Limpiar instancias zombie (sin respuesta hace >2 minutos)
            cleanup_zombie_instances(self.state, max_age_seconds=120)

            if not self._in_cooldown():
                if avg > self.scale_up_threshold:
                    log.info(f"Carga {avg:.1f}% > umbral de scale up ({self.scale_up_threshold}%)")
                    self.scale_up()
                elif avg < self.scale_down_threshold and alive_count > self.min_instances:
                    log.info(f"Carga {avg:.1f}% < umbral de scale down ({self.scale_down_threshold}%)")
                    self.scale_down()
                else:
                    log.info("Carga dentro de rango normal. Sin cambios.")

            time.sleep(self.check_interval)
