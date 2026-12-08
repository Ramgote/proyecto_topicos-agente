"""Configuración aislada del Agente de Administración de Precios.

Soporta Groq (GROQ_API_KEY, GROQ_MODEL) y Google Gemini (GEMINI_API_KEY, GEMINI_MODEL)
leyendo variables de entorno o archivos .env sin requerir dependencias externas.
"""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path


RAIZ_AGENTE = Path(__file__).resolve().parent
RAIZ_BACKEND = RAIZ_AGENTE.parent
RAIZ_PROYECTO = RAIZ_BACKEND.parent

MODELO_GROQ_POR_DEFECTO = "qwen/qwen3.8-27b"
URL_GROQ_POR_DEFECTO = "https://api.groq.com/openai/v1/chat/completions"

MODELO_GEMINI_POR_DEFECTO = "gemini-3.6-flash"
URL_GEMINI_BASE_POR_DEFECTO = "https://generativelanguage.googleapis.com/v1beta/models"


class ErrorConfiguracionLLM(RuntimeError):
    """Se lanza cuando falta la llave o configuración indispensable para consultar el LLM."""


@dataclass(frozen=True)
class ConfiguracionAgente:
    """Parámetros de ejecución para el agente de precios y ofertas."""

    llm_proveedor: str
    groq_api_key: str
    groq_model: str
    groq_url: str
    gemini_api_key: str
    gemini_model: str
    gemini_base_url: str
    timeout_segundos: float
    max_pasos: int
    ruta_politica: Path
    directorio_puntos_control: Path
    ruta_auditoria: Path
    ruta_trazas: Path = RAIZ_AGENTE / "datos" / "trazas_ejecucion.jsonl"

    def proveedor_activo(self) -> str:
        """Determina el proveedor a utilizar ('gemini' o 'groq')."""
        pref = (self.llm_proveedor or "auto").strip().lower()
        if pref in ("gemini", "groq"):
            return pref
        # Modo 'auto': elige el proveedor que tenga llave configurada
        if self.gemini_api_key and not self.groq_api_key:
            return "gemini"
        if self.groq_api_key and not self.gemini_api_key:
            return "groq"
        if self.gemini_api_key:
            return "gemini"
        return "groq"


def _leer_archivo_env(ruta: Path) -> dict[str, str]:
    """Parsea pares CLAVE=VALOR de un archivo .env sin dependencias externas."""
    if not ruta.is_file():
        return {}
    valores: dict[str, str] = {}
    for linea_raw in ruta.read_text(encoding="utf-8").splitlines():
        linea = linea_raw.strip()
        if not linea or linea.startswith("#") or "=" not in linea:
            continue
        clave, _, valor = linea.partition("=")
        clave = clave.strip()
        valor = valor.strip()
        if (valor.startswith('"') and valor.endswith('"')) or (
            valor.startswith("'") and valor.endswith("'")
        ):
            valor = valor[1:-1]
        if clave and valor:
            valores[clave] = valor
    return valores


def cargar_configuracion(requerir_api_key: bool = False) -> ConfiguracionAgente:
    """Combina archivos .env y variables de entorno en ConfiguracionAgente."""
    valores: dict[str, str] = {}
    valores.update(_leer_archivo_env(RAIZ_PROYECTO / ".env"))
    valores.update(_leer_archivo_env(RAIZ_BACKEND / ".env"))
    valores.update(_leer_archivo_env(RAIZ_AGENTE / ".env"))
    for clave, valor in os.environ.items():
        if valor:
            valores[clave] = valor

    proveedor = valores.get("LLM_PROVEEDOR", "auto").strip().lower() or "auto"
    groq_key = valores.get("GROQ_API_KEY", "").strip()
    gemini_key = valores.get("GEMINI_API_KEY", "").strip()

    cfg = ConfiguracionAgente(
        llm_proveedor=proveedor,
        groq_api_key=groq_key,
        groq_model=valores.get("GROQ_MODEL", MODELO_GROQ_POR_DEFECTO).strip()
        or MODELO_GROQ_POR_DEFECTO,
        groq_url=valores.get("GROQ_API_URL", URL_GROQ_POR_DEFECTO).strip()
        or URL_GROQ_POR_DEFECTO,
        gemini_api_key=gemini_key,
        gemini_model=valores.get("GEMINI_MODEL", MODELO_GEMINI_POR_DEFECTO).strip()
        or MODELO_GEMINI_POR_DEFECTO,
        gemini_base_url=valores.get("GEMINI_BASE_URL", URL_GEMINI_BASE_POR_DEFECTO).strip()
        or URL_GEMINI_BASE_POR_DEFECTO,
        timeout_segundos=float(valores.get("AGENTE_PRECIOS_TIMEOUT", "45")),
        max_pasos=int(valores.get("AGENTE_PRECIOS_MAX_PASOS", "8")),
        ruta_politica=RAIZ_AGENTE / "datos" / "politica_comercial.json",
        directorio_puntos_control=RAIZ_AGENTE / "datos" / "puntos_control",
        ruta_auditoria=RAIZ_AGENTE / "datos" / "auditoria_precios.jsonl",
        ruta_trazas=RAIZ_AGENTE / "datos" / "trazas_ejecucion.jsonl",
    )

    if requerir_api_key:
        activo = cfg.proveedor_activo()
        if activo == "gemini" and not cfg.gemini_api_key:
            raise ErrorConfiguracionLLM(
                "Falta GEMINI_API_KEY. Configúrala en el archivo .env o en las variables de entorno."
            )
        if activo == "groq" and not cfg.groq_api_key:
            raise ErrorConfiguracionLLM(
                "Falta GROQ_API_KEY o GEMINI_API_KEY. Configura una llave en .env o variables de entorno."
            )

    return cfg
