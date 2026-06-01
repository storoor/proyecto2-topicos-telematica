# Proyecto 2 — Auto Scaling Group sobre AWS EC2

ST0263 Tópicos Especiales en Telemática, EAFIT 2026-1

## Arquitectura

```
Instancia Principal (EC2)
├── MonitorS       → sondea AppInstances via gRPC (Ping + GetMetrics)
└── ControllerASG  → crea/destruye EC2 según carga promedio
        ↕ memoria compartida (multiprocessing.Manager)

AppInstance 1..N (EC2 t2.micro)
└── MonitorC       → servidor gRPC que responde al MonitorS
```

## Estructura de archivos

```
proyecto2/
├── proto/
│   ├── monitor.proto          # Definición gRPC
│   ├── monitor_pb2.py         # Generado automáticamente
│   └── monitor_pb2_grpc.py    # Generado automáticamente
├── monitor_server/
│   └── monitor_c.py           # Servidor gRPC (corre en AppInstance)
├── monitor_client/
│   └── monitor_s.py           # Cliente gRPC (corre en instancia principal)
├── controller/
│   └── controller_asg.py      # ControllerASG con boto3
├── shared/
│   └── state.py               # Estado compartido entre procesos
├── config/
│   └── config.json            # Parámetros de configuración
├── main.py                    # Punto de entrada instancia principal
├── test_local.py              # Prueba completa en modo local
└── requirements.txt
```

## Instalación

```bash
pip install -r requirements.txt
```

Si los stubs gRPC no están generados:
```bash
python -m grpc_tools.protoc -I./proto \
    --python_out=./proto \
    --grpc_python_out=./proto \
    proto/monitor.proto
```

---

## Modo LOCAL (sin AWS) — Prueba rápida

Levanta 2 MonitorC simulados + MonitorS + ControllerASG en tu máquina:

```bash
python test_local.py
```

O manualmente en terminales separadas:

**Terminal 1 — MonitorC instancia 1:**
```bash
python -m monitor_server.monitor_c --port 50051 --instance-id i-LOCAL-0001
```

**Terminal 2 — MonitorC instancia 2:**
```bash
python -m monitor_server.monitor_c --port 50052 --instance-id i-LOCAL-0002
```

**Terminal 3 — Sistema principal:**
```bash
python main.py --mode local --interval 5 --instances 127.0.0.1:50051 127.0.0.1:50052
```

---

## Modo AWS — Despliegue en producción

### Paso 1: Configurar config/config.json

Editar los siguientes campos con los valores reales de tu cuenta AWS Academy:

```json
{
  "ami_id":            "ami-XXXXXXXXXXXXXXXX",
  "key_name":          "vockey",
  "security_group_id": "sg-XXXXXXXXXXXXXXXX",
  "subnet_id":         "subnet-XXXXXXXXXXXXXXXX",
  "region":            "us-east-1"
}
```

### Paso 2: Crear la AMI base

1. Lanzar manualmente una instancia EC2 `t2.micro` con Ubuntu 22.04.
2. Conectarse via SSH:
   ```bash
   ssh -i vockey.pem ubuntu@<IP_PUBLICA>
   ```
3. Instalar dependencias:
   ```bash
   sudo apt update && sudo apt install -y python3-pip python3-venv git
   git clone <tu_repo> proyecto2
   cd proyecto2
   python3 -m venv venv
   source venv/bin/activate
   pip install -r requirements.txt
   ```
4. Crear servicio systemd para MonitorC (arranque automático):
   ```bash
   sudo nano /etc/systemd/system/monitor_c.service
   ```
   Contenido:
   ```ini
   [Unit]
   Description=MonitorC gRPC Agent
   After=network.target

   [Service]
   User=ubuntu
   WorkingDirectory=/home/ubuntu/proyecto2
   ExecStart=/home/ubuntu/proyecto2/venv/bin/python -m monitor_server.monitor_c --port 50051
   Restart=always
   RestartSec=5

   [Install]
   WantedBy=multi-user.target
   ```
   ```bash
   sudo systemctl daemon-reload
   sudo systemctl enable monitor_c
   sudo systemctl start monitor_c
   ```
5. Verificar que MonitorC corre:
   ```bash
   sudo systemctl status monitor_c
   ```
6. Desde la consola AWS → EC2 → seleccionar instancia → **Acciones → Imagen → Crear imagen**.
   Anotar el `ami-XXXX` resultante y ponerlo en `config/config.json`.

### Paso 3: Configurar credenciales AWS en la instancia principal

```bash
aws configure
# O copiar ~/.aws/credentials desde AWS Academy
```

### Paso 4: Lanzar el sistema principal

```bash
python main.py --mode aws
```

El ControllerASG creará automáticamente las instancias mínimas (2) si no hay ninguna corriendo.

---

## Parámetros de configuración (config.json)

| Campo | Descripción | Por defecto |
|---|---|---|
| `min_instances` | Mínimo de instancias activas | 2 |
| `max_instances` | Máximo de instancias (límite AWS Academy) | 5 |
| `scale_up_threshold` | % de carga para escalar hacia arriba | 70 |
| `scale_down_threshold` | % de carga para escalar hacia abajo | 30 |
| `check_interval` | Segundos entre evaluaciones del ASG | 30 |
| `cooldown_seconds` | Segundos de espera entre escalados | 60 |
| `grpc_port` | Puerto gRPC de MonitorC | 50051 |

---

## Security Group requerido

Asegurarse de que el Security Group tenga estas reglas de entrada (Inbound):

| Puerto | Protocolo | Origen | Para qué |
|---|---|---|---|
| 22 | TCP | Tu IP | SSH |
| 50051 | TCP | 0.0.0.0/0 | gRPC MonitorC |

---

## Protocolo gRPC (monitor.proto)

| Método | Dirección | Descripción |
|---|---|---|
| `Ping` | MonitorS → MonitorC | Heartbeat / detección de vivacidad |
| `GetMetrics` | MonitorS → MonitorC | Obtiene carga CPU simulada (0-100%) |
| `Register` | MonitorS → MonitorC | Notifica IP del MonitorS |
| `Deregister` | ControllerASG → MonitorC | Avisa antes de destruir la instancia |
