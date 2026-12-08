"""Persistencia de puntos de control para pausar y reanudar solicitudes HITL."""

from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
from typing import Any
import uuid


class PuntoControlPrecios:
    """Almacena un archivo JSON por solicitud pausada indexado por `id_solicitud`."""

    def __init__(self, directorio: str | Path) -> None:
        self.directorio = Path(directorio)

    def _ruta_solicitud(self, id_solicitud: str) -> Path:
        limpio = str(id_solicitud).strip()
        if not limpio or "/" in limpio or "\\" in limpio or ".." in limpio:
            raise ValueError(f"Identificador de solicitud inválido: {id_solicitud!r}")
        return self.directorio / f"{limpio}.json"

    def guardar_punto_control(
        self,
        *,
        sesion_id: str,
        mensajes: list[dict[str, Any]],
        resultados_listos: list[dict[str, Any]],
        llamadas_pendientes: list[dict[str, Any]],
        simulacion: dict[str, Any],
        motivos_alerta: list[str],
        traza_herramientas: list[str],
        id_solicitud: str | None = None,
    ) -> dict[str, Any]:
        """Serializa el estado completo de ejecución en estado PENDIENTE_APROBACION."""
        solicitud_id = id_solicitud or f"req-{uuid.uuid4().hex[:8]}"
        estado = {
            "id_solicitud": solicitud_id,
            "sesion_id": sesion_id,
            "estado": "PENDIENTE_APROBACION",
            "guardado_en": datetime.now().isoformat(timespec="seconds"),
            "resuelto_en": None,
            "mensajes": mensajes,
            "resultados_listos": resultados_listos,
            "llamadas_pendientes": llamadas_pendientes,
            "simulacion": simulacion,
            "motivos_alerta": motivos_alerta,
            "traza_herramientas": traza_herramientas,
            "resolucion": None,
        }
        self.directorio.mkdir(parents=True, exist_ok=True)
        ruta = self._ruta_solicitud(solicitud_id)
        ruta.write_text(json.dumps(estado, ensure_ascii=False, indent=2), encoding="utf-8")
        return estado

    def cargar(self, id_solicitud: str) -> dict[str, Any]:
        """Carga el estado completo de una solicitud desde disco."""
        ruta = self._ruta_solicitud(id_solicitud)
        if not ruta.is_file():
            raise FileNotFoundError(f"No se encontró el punto de control '{id_solicitud}'.")
        return json.loads(ruta.read_text(encoding="utf-8"))

    def marcar_resuelto(
        self,
        id_solicitud: str,
        nuevo_estado: str,
        resolucion: dict[str, Any],
    ) -> dict[str, Any]:
        """Actualiza el punto de control a estado APROBADO o RECHAZADO."""
        datos = self.cargar(id_solicitud)
        datos["estado"] = nuevo_estado
        datos["resuelto_en"] = datetime.now().isoformat(timespec="seconds")
        datos["resolucion"] = resolucion
        ruta = self._ruta_solicitud(id_solicitud)
        ruta.write_text(json.dumps(datos, ensure_ascii=False, indent=2), encoding="utf-8")
        return datos

    def listar_pendientes(self) -> list[dict[str, Any]]:
        """Devuelve todas las solicitudes en espera de decisión humana."""
        if not self.directorio.exists():
            return []
        pendientes: list[dict[str, Any]] = []
        for archivo in sorted(self.directorio.glob("*.json"), reverse=True):
            try:
                datos = json.loads(archivo.read_text(encoding="utf-8"))
            except Exception:
                continue
            if datos.get("estado") == "PENDIENTE_APROBACION":
                simulacion = datos.get("simulacion") or {}
                pendientes.append(
                    {
                        "id_solicitud": datos["id_solicitud"],
                        "sesion_id": datos.get("sesion_id", "default"),
                        "estado": datos["estado"],
                        "guardado_en": datos.get("guardado_en"),
                        "motivos_alerta": datos.get("motivos_alerta") or [],
                        "resumen_cambios": simulacion.get("resumen_cambios") or [],
                        "impacto_financiero_total": float(
                            simulacion.get("impacto_financiero_total") or 0.0
                        ),
                    }
                )
        return pendientes
