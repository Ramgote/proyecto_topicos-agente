"""Puerta humana (HITL): modelos de decisión y punto de interrupción/reanudación."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any


DECISIONES_VALIDAS = ("APROBAR", "RECHAZAR", "MODIFICAR_Y_APROBAR")


@dataclass
class LlamadaPendiente:
    """Llamada a herramienta serializable mientras espera autorización humana."""

    id: str
    nombre: str
    entrada: dict[str, Any]

    def a_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def desde_dict(cls, datos: dict[str, Any]) -> "LlamadaPendiente":
        return cls(
            id=str(datos["id"]),
            nombre=str(datos["nombre"]),
            entrada=dict(datos.get("entrada") or {}),
        )


@dataclass
class DecisionHumana:
    """Decisión emitida por un supervisor humano ante una solicitud interceptada."""

    decision: str
    supervisor: str = "admin"
    comentario: str | None = None
    porcentaje_ajustado: float | None = None

    def __post_init__(self) -> None:
        normalizada = str(self.decision or "").strip().upper()
        equivalencias = {
            "APROBAR": "APROBAR",
            "RECHAZAR": "RECHAZAR",
            "MODIFICAR_Y_APROBAR": "MODIFICAR_Y_APROBAR",
            "EDITAR": "MODIFICAR_Y_APROBAR",
        }
        if normalizada not in equivalencias:
            raise ValueError(
                f"Decisión '{self.decision}' no válida. Usa: {', '.join(DECISIONES_VALIDAS)}."
            )
        self.decision = equivalencias[normalizada]
        if self.decision == "MODIFICAR_Y_APROBAR":
            if self.porcentaje_ajustado is None:
                raise ValueError("Para MODIFICAR_Y_APROBAR debes indicar porcentaje_ajustado.")
            pct = float(self.porcentaje_ajustado)
            if pct <= 0 or pct >= 100:
                raise ValueError("El porcentaje_ajustado debe ser mayor a 0 y menor a 100.")
            self.porcentaje_ajustado = pct


class PuertaHumana:
    """Interfaz base de revisión humana."""

    def pedir(self, llamada: LlamadaPendiente, contexto: dict[str, Any]) -> DecisionHumana | None:
        raise NotImplementedError


class PuertaDiferida(PuertaHumana):
    """Pausa el agente devolviendo None para que un administrador decida vía API/UI."""

    def pedir(self, llamada: LlamadaPendiente, contexto: dict[str, Any]) -> None:
        return None


class PuertaFija(PuertaHumana):
    """Puerta determinista para pruebas automáticas síncronas."""

    def __init__(self, decision: DecisionHumana) -> None:
        self.decision = decision
        self.consultas: list[LlamadaPendiente] = []

    def pedir(self, llamada: LlamadaPendiente, contexto: dict[str, Any]) -> DecisionHumana:
        self.consultas.append(llamada)
        return self.decision


def procesar_decision_humana(
    id_solicitud: str,
    decision: str,
    supervisor: str,
    comentario: str | None = None,
    porcentaje_ajustado: float | None = None,
    agente: Any | None = None,
) -> dict[str, Any]:
    """Punto de entrada funcional para resolver una solicitud pausada en Puerta Humana."""
    from .agente_administrador import AgenteAdministradorPrecios

    orquestador = agente or AgenteAdministradorPrecios()
    decision_obj = DecisionHumana(
        decision=decision,
        supervisor=supervisor,
        comentario=comentario,
        porcentaje_ajustado=porcentaje_ajustado,
    )
    return orquestador.reanudar(id_solicitud=id_solicitud, decision=decision_obj)
