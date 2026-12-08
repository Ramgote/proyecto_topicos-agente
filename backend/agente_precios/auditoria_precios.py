"""Bitácora inmutable de auditoría para decisiones humanas y cambios de precios."""

from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
from typing import Any
import uuid


class AuditoriaPrecios:
    """Registra eventos de forma append-only en formato JSONL."""

    def __init__(self, ruta_jsonl: str | Path) -> None:
        self.ruta = Path(ruta_jsonl)

    def registrar(
        self,
        evento: str,
        *,
        id_solicitud: str | None = None,
        usuario_solicitante: str = "admin",
        supervisor_aprobador: str = "politica_automatica",
        decision: str = "EJECUCION_AUTOMATICA",
        productos_afectados: list[dict[str, Any]] | None = None,
        razones_politica: list[str] | None = None,
        comentario: str = "",
        motivo: str = "",
    ) -> dict[str, Any]:
        """Agrega una línea inmutable a la bitácora y devuelve el registro creado."""
        registro = {
            "id_auditoria": f"aud-{uuid.uuid4().hex[:8]}",
            "timestamp": datetime.now().isoformat(timespec="seconds"),
            "evento": evento,
            "id_solicitud": id_solicitud,
            "usuario_solicitante": usuario_solicitante,
            "supervisor_aprobador": supervisor_aprobador,
            "decision": decision,
            "motivo": motivo,
            "productos_afectados": productos_afectados or [],
            "razones_politica": razones_politica or [],
            "comentario": comentario,
        }
        self.ruta.parent.mkdir(parents=True, exist_ok=True)
        with self.ruta.open("a", encoding="utf-8") as archivo:
            archivo.write(json.dumps(registro, ensure_ascii=False) + "\n")
        return registro

    def leer(self, limite: int | None = None) -> list[dict[str, Any]]:
        """Devuelve los registros de auditoría (los más recientes primero si se indica límite)."""
        if not self.ruta.exists():
            return []
        lineas = self.ruta.read_text(encoding="utf-8").splitlines()
        registros = [json.loads(linea) for linea in lineas if linea.strip()]
        if limite is not None:
            return list(reversed(registros))[:limite]
        return registros

    def buscar_por_id(self, id_auditoria: str) -> dict[str, Any] | None:
        """Busca un registro de auditoría específico por su identificador."""
        for registro in self.leer():
            if registro.get("id_auditoria") == id_auditoria:
                return registro
        return None
