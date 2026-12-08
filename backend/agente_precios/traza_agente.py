"""Registro estructurado de pensamientos, llamadas a herramientas, observaciones y rutas."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
import json
import logging
from pathlib import Path
from typing import Any


logger = logging.getLogger("agente_precios")


@dataclass
class EventoTraza:
    """Evento individual dentro de una ejecución del agente."""

    tipo: str
    detalle: Any


@dataclass
class TrazaAgente:
    """Almacena la traza estructurada de una consulta para auditoría y respuesta API."""

    activa: bool = True
    eventos: list[EventoTraza] = field(default_factory=list)
    herramientas_invocadas: list[str] = field(default_factory=list)
    pensamientos: list[str] = field(default_factory=list)
    ruta_seleccionada: str = "pendiente"
    resultados_estructurados: dict[str, Any] = field(default_factory=dict)

    def registrar_entrada(self, mensaje: str) -> None:
        self.eventos.append(EventoTraza("entrada", mensaje))
        if self.activa:
            logger.info("Usuario: %s", mensaje)

    def registrar_pensamiento(self, pensamiento: str) -> None:
        limpio = (pensamiento or "").strip()
        if not limpio:
            return
        self.pensamientos.append(limpio)
        self.eventos.append(EventoTraza("pensamiento", limpio))

    def registrar_accion(self, nombre_herramienta: str, entrada: dict[str, Any], nivel: str) -> None:
        if nombre_herramienta not in self.herramientas_invocadas:
            self.herramientas_invocadas.append(nombre_herramienta)
        self.eventos.append(
            EventoTraza(
                "accion",
                {"herramienta": nombre_herramienta, "nivel": nivel, "entrada": entrada},
            )
        )
        if self.activa:
            logger.info("Acción [%s] (%s): %s", nombre_herramienta, nivel, entrada)

    def registrar_observacion(self, nombre_herramienta: str, contenido: str, es_error: bool = False) -> None:
        self.eventos.append(
            EventoTraza(
                "observacion",
                {"herramienta": nombre_herramienta, "es_error": es_error, "contenido": contenido[:600]},
            )
        )
        if es_error:
            self.resultados_estructurados["error_servicio"] = {
                "herramienta": nombre_herramienta,
                "mensaje": contenido,
            }
            return

        try:
            datos = json.loads(contenido)
        except Exception:
            return

        if nombre_herramienta == "clasificar_intencion_tienda" and isinstance(datos, dict):
            self.resultados_estructurados["clasificacion"] = datos
        elif nombre_herramienta == "consultar_productos_por_filtro" and isinstance(datos, list):
            self.resultados_estructurados["productos_consultados"] = datos
        elif nombre_herramienta == "simular_impacto_descuento" and isinstance(datos, dict):
            self.resultados_estructurados["simulacion"] = datos
        elif nombre_herramienta in ("aplicar_cambio_precios", "restaurar_precios_anteriores") and isinstance(datos, dict):
            self.resultados_estructurados["cambios_aplicados"] = datos

    def registrar_nota(self, etiqueta: str, detalle: str) -> None:
        self.eventos.append(EventoTraza("nota", {"etiqueta": etiqueta, "detalle": detalle}))
        if self.activa:
            logger.info("%s: %s", etiqueta, detalle)

    def exportar_registro(self) -> list[dict[str, Any]]:
        """Devuelve la lista serializable de eventos de ejecución."""
        return [asdict(ev) for ev in self.eventos]

    def guardar_jsonl(self, ruta: Path, sesion_id: str, estado: str, respuesta_texto: str) -> None:
        """Persiste la traza completa en disco para reproducibilidad de demostraciones."""
        registro = {
            "timestamp": datetime.now().isoformat(timespec="seconds"),
            "sesion_id": sesion_id,
            "estado": estado,
            "ruta_seleccionada": self.ruta_seleccionada,
            "herramientas_invocadas": self.herramientas_invocadas,
            "eventos": self.exportar_registro(),
            "respuesta_texto": respuesta_texto,
        }
        ruta.parent.mkdir(parents=True, exist_ok=True)
        with ruta.open("a", encoding="utf-8") as archivo:
            archivo.write(json.dumps(registro, ensure_ascii=False) + "\n")
