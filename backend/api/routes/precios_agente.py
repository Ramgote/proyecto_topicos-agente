"""Rutas REST para el Agente Administrador de Precios, Ofertas y Descuentos."""

from __future__ import annotations

from typing import Any, Literal
from fastapi import APIRouter, Query, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, field_validator

from agente_precios.agente_administrador import (
    AgenteAdministradorPrecios,
    ErrorSolicitudNoPendiente,
)
from agente_precios.auditoria_precios import AuditoriaPrecios
from agente_precios.cliente_llm import ErrorLlamadaLLM
from agente_precios.configuracion import ErrorConfiguracionLLM, cargar_configuracion
from agente_precios.puerta_humana import DecisionHumana
from agente_precios.punto_control import PuntoControlPrecios


router = APIRouter(prefix="/api/agente-precios", tags=["Agente de Precios (HITL)"])


# ------------------------------------------------------------------------------
# Esquemas Pydantic en español
# ------------------------------------------------------------------------------

class ConsultarAgenteRequest(BaseModel):
    """Solicitud de consulta o acción al agente administrador de precios."""

    mensaje: str = Field(..., description="Instrucción en lenguaje natural del administrador.")
    sesion_id: str = Field(default="admin-web", description="Identificador de sesión.")

    @field_validator("mensaje")
    @classmethod
    def validar_mensaje(cls, valor: str) -> str:
        limpio = valor.strip()
        if not limpio or len(limpio) < 3:
            raise ValueError("El mensaje debe contener al menos 3 caracteres no vacíos.")
        if len(limpio) > 1000:
            raise ValueError("El mensaje excede el límite permitido de 1000 caracteres.")
        return limpio


class SolicitudAprobacionResumen(BaseModel):
    """Resumen de simulación financiera enviado al frontend cuando se requiere HITL."""

    id_solicitud: str
    motivos_alerta: list[str] = Field(default_factory=list)
    resumen_cambios: list[dict[str, Any]] = Field(default_factory=list)
    impacto_financiero_total: float = 0.0


class ConsultarAgenteResponse(BaseModel):
    """Respuesta del endpoint /api/agente-precios/consultar."""

    estado: Literal["COMPLETADO", "PENDIENTE_APROBACION"]
    respuesta_texto: str
    ruta_seleccionada: str = "consulta"
    traza_herramientas: list[str] = Field(default_factory=list)
    registro_ejecucion: list[dict[str, Any]] = Field(default_factory=list)
    datos_estructurados: dict[str, Any] = Field(default_factory=dict)
    solicitud_aprobacion: SolicitudAprobacionResumen | None = None


class ResolverSolicitudRequest(BaseModel):
    """Solicitud para aprobar, modificar o rechazar un punto de control HITL."""

    id_solicitud: str = Field(..., description="UUID de la solicitud pendiente.")
    decision: Literal["APROBAR", "RECHAZAR", "MODIFICAR_Y_APROBAR"]
    supervisor: str = Field(default="Administrador", description="Nombre o cuenta del aprobador.")
    comentario: str | None = Field(default="", description="Motivo o comentario de la decisión.")
    porcentaje_ajustado: float | None = Field(
        default=None,
        description="Nuevo porcentaje de descuento cuando decision es MODIFICAR_Y_APROBAR.",
    )

    @field_validator("id_solicitud")
    @classmethod
    def validar_id(cls, valor: str) -> str:
        limpio = valor.strip()
        if not limpio:
            raise ValueError("El id_solicitud es obligatorio.")
        return limpio


class ResolverSolicitudResponse(BaseModel):
    """Respuesta tras resolver una solicitud HITL."""

    estado: Literal["APROBADO", "RECHAZADO"]
    respuesta_texto: str
    auditoria_id: str


def _crear_agente() -> AgenteAdministradorPrecios:
    """Factoría del orquestador (facilita reemplazo en pruebas unitarias)."""
    return AgenteAdministradorPrecios(configuracion=cargar_configuracion(requerir_api_key=False))


# ------------------------------------------------------------------------------
# Endpoints REST
# ------------------------------------------------------------------------------

@router.post(
    "/consultar",
    response_model=ConsultarAgenteResponse,
    summary="Enviar instrucción al Agente de Precios (Tool-Use + HITL)",
)
async def consultar_agente(solicitud: ConsultarAgenteRequest) -> Any:
    """Ejecuta el agente administrador y devuelve respuesta final o solicitud HITL."""
    try:
        agente = _crear_agente()
        resultado = agente.consultar(mensaje=solicitud.mensaje, sesion_id=solicitud.sesion_id)
        return ConsultarAgenteResponse(**resultado)
    except ErrorConfiguracionLLM as exc:
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"error": "Configuración LLM pendiente", "detalle": str(exc)},
        )
    except ErrorLlamadaLLM as exc:
        return JSONResponse(
            status_code=status.HTTP_502_BAD_GATEWAY,
            content={"error": "Error al consultar el modelo LLM", "detalle": str(exc)},
        )


@router.post(
    "/resolver",
    response_model=ResolverSolicitudResponse,
    summary="Aprobar, ajustar o rechazar una solicitud pendiente",
)
async def resolver_solicitud(solicitud: ResolverSolicitudRequest) -> Any:
    """Reanuda el punto de control aplicando la decisión humana y registrando auditoría."""
    try:
        decision = DecisionHumana(
            decision=solicitud.decision,
            supervisor=solicitud.supervisor,
            comentario=solicitud.comentario,
            porcentaje_ajustado=solicitud.porcentaje_ajustado,
        )
        agente = _crear_agente()
        resultado = agente.reanudar(id_solicitud=solicitud.id_solicitud, decision=decision)
        return ResolverSolicitudResponse(
            estado=resultado["estado"],
            respuesta_texto=resultado["respuesta_texto"],
            auditoria_id=resultado["auditoria_id"],
        )
    except FileNotFoundError as exc:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={"error": "Solicitud no encontrada", "detalle": str(exc)},
        )
    except (ErrorSolicitudNoPendiente, ValueError) as exc:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={"error": "Decisión inválida o solicitud ya resuelta", "detalle": str(exc)},
        )


@router.get(
    "/pendientes",
    summary="Listar solicitudes pausadas pendientes de aprobación humana",
)
async def listar_pendientes() -> dict[str, Any]:
    """Devuelve las solicitudes en espera de revisión en `punto_control.py`."""
    cfg = cargar_configuracion(requerir_api_key=False)
    pc = PuntoControlPrecios(cfg.directorio_puntos_control)
    pendientes = pc.listar_pendientes()
    return {"total": len(pendientes), "pendientes": pendientes}


@router.get(
    "/auditoria",
    summary="Consultar bitácora inmutable de decisiones y cambios de precios",
)
async def consultar_auditoria(
    limite: int = Query(default=50, ge=1, le=500),
) -> dict[str, Any]:
    """Devuelve los registros de auditoría más recientes."""
    cfg = cargar_configuracion(requerir_api_key=False)
    auditoria = AuditoriaPrecios(cfg.ruta_auditoria)
    registros = auditoria.leer(limite=limite)
    return {"total": len(registros), "registros": registros}
