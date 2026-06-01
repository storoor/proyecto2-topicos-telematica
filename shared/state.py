"""
shared/state.py

Estado compartido entre MonitorS y ControllerASG usando
multiprocessing.Manager para sincronización entre procesos.
"""

from multiprocessing import Manager


def create_shared_state(manager: Manager) -> dict:
    """
    Crea y retorna el estado compartido inicial.

    Estructura:
    {
        "instances": [
            {
                "ip": "10.0.0.1",
                "instance_id": "i-XXXX",   # None si aún no se conoce
                "alive": False,
                "load": 0.0,
                "port": 50051,
                "last_seen": 0.0           # timestamp Unix
            },
            ...
        ]
    }
    """
    instances = manager.list()

    state = manager.dict()
    state["instances"] = instances

    return state


def get_alive_instances(state: dict) -> list:
    """Retorna solo las instancias vivas."""
    return [i for i in state["instances"] if i.get("alive", False)]


def get_average_load(state: dict) -> float:
    """Calcula el promedio de carga de las instancias vivas."""
    alive = get_alive_instances(state)
    if not alive:
        return 0.0
    loads = [i.get("load") or 0.0 for i in alive]  # None-safe
    return sum(loads) / len(loads)


def add_instance(state: dict, ip: str, instance_id: str = None, port: int = 50051):
    """Agrega una nueva instancia al estado compartido."""
    import time
    instances = state["instances"]
    # Evitar duplicados por IP
    for inst in instances:
        if inst["ip"] == ip:
            return
    instances.append({
        "ip": ip,
        "instance_id": instance_id,
        "alive": False,
        "load": 0.0,
        "port": port,
        "last_seen": time.time()
    })
    state["instances"] = instances


def remove_instance(state: dict, instance_id: str):
    """Elimina una instancia del estado compartido por su instance_id."""
    instances = state["instances"]
    updated = [i for i in instances if i.get("instance_id") != instance_id]
    state["instances"] = updated


def update_instance(state: dict, ip: str, **kwargs):
    """Actualiza los campos de una instancia identificada por IP."""
    import time
    instances = list(state["instances"])
    for i, inst in enumerate(instances):
        if inst["ip"] == ip:
            inst = dict(inst)
            inst.update(kwargs)
            inst["last_seen"] = time.time()
            instances[i] = inst
            break
    state["instances"] = instances


def cleanup_zombie_instances(state: dict, max_age_seconds: int = 120):
    """
    Elimina instancias que llevan más de max_age_seconds sin responder (alive=False).
    Evita que state['instances'] crezca indefinidamente.
    """
    import time
    now = time.time()
    instances = list(state["instances"])
    cleaned = []
    for inst in instances:
        age = now - inst.get("last_seen", now)
        if not inst.get("alive") and inst.get("instance_id") and age > max_age_seconds:
            import logging
            logging.getLogger("shared.state").warning(
                f"Eliminando instancia zombie: {inst.get('instance_id')} "
                f"(sin respuesta hace {int(age)}s)"
            )
        else:
            cleaned.append(inst)
    state["instances"] = cleaned
