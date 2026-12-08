"""Clientes LLM sobre REST usando únicamente la librería estándar (`urllib.request`).

Soporta:
  - Groq Chat Completions (`ClienteGroq`, ej. `qwen/qwen3.8-27b`)
  - Google Gemini `generateContent` (`ClienteGemini`, ej. `gemini-3.6-flash`)
"""

from __future__ import annotations

from dataclasses import dataclass, field
import http.client
import json
import re
import time
from typing import Any
import urllib.error
import urllib.request
import uuid

from .configuracion import ConfiguracionAgente, ErrorConfiguracionLLM


class ErrorLlamadaLLM(RuntimeError):
    """Error al comunicarse con la API del LLM o interpretar su respuesta."""


@dataclass
class LlamadaHerramienta:
    """Representación normalizada de una llamada a herramienta solicitada por el LLM."""

    id: str
    nombre: str
    entrada: dict[str, Any]
    metadatos: dict[str, Any] = field(default_factory=dict)


@dataclass
class RespuestaLLM:
    """Respuesta normalizada de una llamada al modelo."""

    texto: str
    pensamientos: list[str] = field(default_factory=list)
    llamadas: list[LlamadaHerramienta] = field(default_factory=list)
    motivo_parada: str = "stop"
    modelo: str = ""
    tokens_entrada: int = 0
    tokens_salida: int = 0

    @property
    def requiere_herramientas(self) -> bool:
        return len(self.llamadas) > 0


@dataclass
class UsoLLM:
    """Acumulador de llamadas y consumo de tokens."""

    llamadas: int = 0
    tokens_entrada: int = 0
    tokens_salida: int = 0

    def registrar(self, respuesta: RespuestaLLM) -> None:
        self.llamadas += 1
        self.tokens_entrada += respuesta.tokens_entrada
        self.tokens_salida += respuesta.tokens_salida


def separar_pensamiento_qwen(contenido: str | None) -> tuple[str, list[str]]:
    """Extrae bloques <think>...</think> de Qwen3 para mantener limpia la respuesta final."""
    if not contenido:
        return "", []
    pensamientos = [
        bloque.strip()
        for bloque in re.findall(r"<think>(.*?)</think>", contenido, flags=re.DOTALL)
        if bloque.strip()
    ]
    texto_limpio = re.sub(r"<think>.*?</think>", "", contenido, flags=re.DOTALL).strip()
    return texto_limpio, pensamientos


def mensaje_asistente_api(respuesta: RespuestaLLM) -> dict[str, Any]:
    """Construye el mensaje `assistant` serializable (compatible con punto de control)."""
    mensaje: dict[str, Any] = {"role": "assistant"}
    mensaje["content"] = respuesta.texto if respuesta.texto else None
    if respuesta.llamadas:
        tool_calls: list[dict[str, Any]] = []
        for llamada in respuesta.llamadas:
            tc: dict[str, Any] = {
                "id": llamada.id,
                "type": "function",
                "function": {
                    "name": llamada.nombre,
                    "arguments": json.dumps(llamada.entrada, ensure_ascii=False),
                },
            }
            if llamada.metadatos.get("thought_signature"):
                tc["thought_signature"] = llamada.metadatos["thought_signature"]
            tool_calls.append(tc)
        mensaje["tool_calls"] = tool_calls
    return mensaje


def mensaje_herramienta_api(id_llamada: str, contenido: str) -> dict[str, Any]:
    """Construye el mensaje `tool` con el resultado de una herramienta."""
    return {
        "role": "tool",
        "tool_call_id": id_llamada,
        "content": contenido,
    }


def _sanitizar_mensajes_openai(mensajes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Elimina metadatos internos (ej. thought_signature) antes de enviar a Groq."""
    limpios: list[dict[str, Any]] = []
    for msg in mensajes:
        if msg.get("role") == "assistant" and msg.get("tool_calls"):
            copia = dict(msg)
            copia["tool_calls"] = [
                {
                    "id": tc["id"],
                    "type": tc.get("type", "function"),
                    "function": tc["function"],
                }
                for tc in msg["tool_calls"]
            ]
            limpios.append(copia)
        else:
            limpios.append(msg)
    return limpios


def _esquema_a_gemini(esquema: dict[str, Any]) -> dict[str, Any]:
    """Convierte JSON Schema estándar al subconjunto aceptado por Gemini `parameters`."""
    resultado: dict[str, Any] = {}
    for clave, valor in esquema.items():
        if clave == "additionalProperties":
            continue
        if clave == "type" and isinstance(valor, list):
            tipos = [t for t in valor if t != "null"]
            resultado["type"] = tipos[0] if tipos else "string"
            if "null" in valor:
                resultado["nullable"] = True
        elif clave == "properties" and isinstance(valor, dict):
            resultado["properties"] = {
                prop: _esquema_a_gemini(sub) for prop, sub in valor.items()
            }
        elif clave == "items" and isinstance(valor, dict):
            resultado["items"] = _esquema_a_gemini(valor)
        else:
            resultado[clave] = valor
    return resultado


def _herramientas_a_gemini(herramientas: list[dict[str, Any]] | None) -> list[dict[str, Any]] | None:
    """Convierte definiciones de tools a `functionDeclarations` de Gemini."""
    if not herramientas:
        return None
    declaraciones: list[dict[str, Any]] = []
    for h in herramientas:
        fn = h.get("function") or {}
        decl: dict[str, Any] = {
            "name": fn.get("name", ""),
            "description": fn.get("description", ""),
        }
        if fn.get("parameters"):
            decl["parameters"] = _esquema_a_gemini(fn["parameters"])
        declaraciones.append(decl)
    return [{"functionDeclarations": declaraciones}]


def _mensajes_a_gemini(mensajes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Convierte historial normalizado (user/assistant/tool) al formato `contents` de Gemini."""
    contents: list[dict[str, Any]] = []
    nombres_por_id: dict[str, str] = {}
    partes_tool_pendientes: list[dict[str, Any]] = []

    def volcar_tools() -> None:
        nonlocal partes_tool_pendientes
        if partes_tool_pendientes:
            contents.append({"role": "user", "parts": partes_tool_pendientes})
            partes_tool_pendientes = []

    for msg in mensajes:
        rol = msg.get("role")
        if rol == "tool":
            id_call = str(msg.get("tool_call_id") or "")
            nombre = nombres_por_id.get(id_call, "herramienta")
            contenido_raw = msg.get("content") or ""
            try:
                respuesta_obj = json.loads(contenido_raw)
                if not isinstance(respuesta_obj, dict):
                    respuesta_obj = {"result": respuesta_obj}
            except Exception:
                respuesta_obj = {"result": str(contenido_raw)}
            partes_tool_pendientes.append(
                {
                    "functionResponse": {
                        "name": nombre,
                        "response": respuesta_obj,
                    }
                }
            )
            continue

        volcar_tools()

        if rol == "user":
            contents.append({"role": "user", "parts": [{"text": str(msg.get("content") or "")}]})
        elif rol == "assistant":
            partes: list[dict[str, Any]] = []
            texto = msg.get("content")
            if isinstance(texto, str) and texto.strip():
                partes.append({"text": texto})
            for tc in msg.get("tool_calls") or []:
                fn = tc.get("function") or {}
                nombre = str(fn.get("name") or "")
                id_call = str(tc.get("id") or "")
                if id_call and nombre:
                    nombres_por_id[id_call] = nombre
                args_raw = fn.get("arguments") or "{}"
                try:
                    args = json.loads(args_raw) if isinstance(args_raw, str) else dict(args_raw)
                except Exception:
                    args = {}
                parte_fc: dict[str, Any] = {"functionCall": {"name": nombre, "args": args}}
                if tc.get("thought_signature"):
                    parte_fc["thoughtSignature"] = tc["thought_signature"]
                partes.append(parte_fc)
            if partes:
                contents.append({"role": "model", "parts": partes})

    volcar_tools()
    return contents


class ClienteGroq:
    """Cliente minimalista sobre `urllib.request` para Groq Chat Completions con tools."""

    def __init__(self, configuracion: ConfiguracionAgente) -> None:
        self.configuracion = configuracion
        self.uso = UsoLLM()

    def completar(
        self,
        mensajes: list[dict[str, Any]],
        sistema: str | None = None,
        herramientas: list[dict[str, Any]] | None = None,
        temperatura: float = 0.2,
        max_tokens: int = 4096,
    ) -> RespuestaLLM:
        """Envía una conversación a Groq y devuelve una RespuestaLLM normalizada."""
        if not self.configuracion.groq_api_key:
            raise ErrorConfiguracionLLM(
                "Falta GROQ_API_KEY. Configura la llave en .env o en las variables de entorno."
            )

        lista_mensajes: list[dict[str, Any]] = []
        if sistema:
            lista_mensajes.append({"role": "system", "content": sistema})
        lista_mensajes.extend(_sanitizar_mensajes_openai(mensajes))

        carga: dict[str, Any] = {
            "model": self.configuracion.groq_model,
            "messages": lista_mensajes,
            "temperature": temperatura,
            "max_tokens": max_tokens,
        }
        if herramientas:
            carga["tools"] = herramientas
            carga["tool_choice"] = "auto"

        datos_bytes = json.dumps(carga, ensure_ascii=False).encode("utf-8")
        peticion = urllib.request.Request(
            self.configuracion.groq_url,
            data=datos_bytes,
            method="POST",
            headers={
                "Authorization": f"Bearer {self.configuracion.groq_api_key}",
                "Content-Type": "application/json",
                "Accept": "application/json",
                "User-Agent": "ProyectoTopicos-AgentePrecios/1.0",
            },
        )

        for intento in range(2):
            try:
                with urllib.request.urlopen(
                    peticion, timeout=self.configuracion.timeout_segundos
                ) as resp:
                    cuerpo = json.loads(resp.read().decode("utf-8"))
                break
            except http.client.RemoteDisconnected as exc:
                if intento == 0:
                    time.sleep(0.5)
                    continue
                raise ErrorLlamadaLLM(f"Conexión cerrada por Groq: {exc}") from exc
            except urllib.error.HTTPError as exc:
                detalle = exc.read().decode("utf-8", errors="ignore")
                raise ErrorLlamadaLLM(f"Error HTTP {exc.code} desde Groq: {detalle}") from exc
            except urllib.error.URLError as exc:
                raise ErrorLlamadaLLM(f"Error de red al conectar con Groq: {exc.reason}") from exc
            except Exception as exc:
                raise ErrorLlamadaLLM(f"Error inesperado al consultar Groq: {exc}") from exc

        respuesta = self._parsear_respuesta(cuerpo)
        self.uso.registrar(respuesta)
        return respuesta

    def _parsear_respuesta(self, cuerpo: dict[str, Any]) -> RespuestaLLM:
        opciones = cuerpo.get("choices") or []
        if not opciones:
            raise ErrorLlamadaLLM(f"Respuesta vacía de Groq: {cuerpo}")

        eleccion = opciones[0]
        mensaje = eleccion.get("message") or {}
        texto, pensamientos = separar_pensamiento_qwen(mensaje.get("content"))

        razonamiento_extra = mensaje.get("reasoning")
        if isinstance(razonamiento_extra, str) and razonamiento_extra.strip():
            pensamientos.append(razonamiento_extra.strip())

        llamadas: list[LlamadaHerramienta] = []
        for tc in mensaje.get("tool_calls") or []:
            funcion = tc.get("function") or {}
            args_raw = funcion.get("arguments") or "{}"
            try:
                entrada = json.loads(args_raw) if isinstance(args_raw, str) else dict(args_raw)
            except json.JSONDecodeError:
                entrada = {}
            llamadas.append(
                LlamadaHerramienta(
                    id=str(tc.get("id") or ""),
                    nombre=str(funcion.get("name") or ""),
                    entrada=entrada,
                )
            )

        uso = cuerpo.get("usage") or {}
        return RespuestaLLM(
            texto=texto,
            pensamientos=pensamientos,
            llamadas=llamadas,
            motivo_parada=str(eleccion.get("finish_reason") or "stop"),
            modelo=str(cuerpo.get("model") or self.configuracion.groq_model),
            tokens_entrada=int(uso.get("prompt_tokens") or 0),
            tokens_salida=int(uso.get("completion_tokens") or 0),
        )


class ClienteGemini:
    """Cliente sobre `urllib.request` para Google Gemini (`generateContent`) con function calling."""

    def __init__(self, configuracion: ConfiguracionAgente) -> None:
        self.configuracion = configuracion
        self.uso = UsoLLM()

    def completar(
        self,
        mensajes: list[dict[str, Any]],
        sistema: str | None = None,
        herramientas: list[dict[str, Any]] | None = None,
        temperatura: float = 0.2,
        max_tokens: int = 4096,
    ) -> RespuestaLLM:
        """Envía una conversación a Gemini y devuelve una RespuestaLLM normalizada."""
        if not self.configuracion.gemini_api_key:
            raise ErrorConfiguracionLLM(
                "Falta GEMINI_API_KEY. Configura la llave en .env o en las variables de entorno."
            )

        url = (
            f"{self.configuracion.gemini_base_url.rstrip('/')}/"
            f"{self.configuracion.gemini_model}:generateContent"
        )

        carga: dict[str, Any] = {
            "contents": _mensajes_a_gemini(mensajes),
            "generationConfig": {
                "temperature": temperatura,
                "maxOutputTokens": max_tokens,
            },
        }
        if sistema:
            carga["systemInstruction"] = {"parts": [{"text": sistema}]}
        tools_gemini = _herramientas_a_gemini(herramientas)
        if tools_gemini:
            carga["tools"] = tools_gemini

        datos_bytes = json.dumps(carga, ensure_ascii=False).encode("utf-8")
        peticion = urllib.request.Request(
            url,
            data=datos_bytes,
            method="POST",
            headers={
                "x-goog-api-key": self.configuracion.gemini_api_key,
                "Content-Type": "application/json",
                "Accept": "application/json",
                "User-Agent": "ProyectoTopicos-AgentePrecios/1.0",
            },
        )

        for intento in range(2):
            try:
                with urllib.request.urlopen(
                    peticion, timeout=self.configuracion.timeout_segundos
                ) as resp:
                    cuerpo = json.loads(resp.read().decode("utf-8"))
                break
            except http.client.RemoteDisconnected as exc:
                if intento == 0:
                    time.sleep(0.5)
                    continue
                raise ErrorLlamadaLLM(f"Conexión cerrada por Gemini: {exc}") from exc
            except urllib.error.HTTPError as exc:
                detalle = exc.read().decode("utf-8", errors="ignore")
                raise ErrorLlamadaLLM(f"Error HTTP {exc.code} desde Gemini: {detalle}") from exc
            except urllib.error.URLError as exc:
                raise ErrorLlamadaLLM(f"Error de red al conectar con Gemini: {exc.reason}") from exc
            except Exception as exc:
                raise ErrorLlamadaLLM(f"Error inesperado al consultar Gemini: {exc}") from exc

        respuesta = self._parsear_respuesta(cuerpo)
        self.uso.registrar(respuesta)
        return respuesta

    def _parsear_respuesta(self, cuerpo: dict[str, Any]) -> RespuestaLLM:
        candidatos = cuerpo.get("candidates") or []
        if not candidatos:
            raise ErrorLlamadaLLM(f"Respuesta vacía de Gemini: {cuerpo}")

        candidato = candidatos[0]
        contenido = candidato.get("content") or {}
        partes = contenido.get("parts") or []

        textos: list[str] = []
        pensamientos: list[str] = []
        llamadas: list[LlamadaHerramienta] = []

        for idx, parte in enumerate(partes):
            if parte.get("thought") and isinstance(parte.get("text"), str):
                if parte["text"].strip():
                    pensamientos.append(parte["text"].strip())
                continue
            if isinstance(parte.get("text"), str) and parte["text"].strip():
                textos.append(parte["text"].strip())
            if "functionCall" in parte:
                fc = parte["functionCall"] or {}
                metadatos: dict[str, Any] = {}
                if parte.get("thoughtSignature"):
                    metadatos["thought_signature"] = parte["thoughtSignature"]
                llamadas.append(
                    LlamadaHerramienta(
                        id=f"gemini-call-{idx}-{uuid.uuid4().hex[:6]}",
                        nombre=str(fc.get("name") or ""),
                        entrada=dict(fc.get("args") or {}),
                        metadatos=metadatos,
                    )
                )

        uso = cuerpo.get("usageMetadata") or {}
        return RespuestaLLM(
            texto="\n".join(textos).strip(),
            pensamientos=pensamientos,
            llamadas=llamadas,
            motivo_parada=str(candidato.get("finishReason") or "STOP"),
            modelo=str(cuerpo.get("modelVersion") or self.configuracion.gemini_model),
            tokens_entrada=int(uso.get("promptTokenCount") or 0),
            tokens_salida=int(uso.get("candidatesTokenCount") or 0),
        )


def crear_cliente_llm(configuracion: ConfiguracionAgente) -> ClienteGroq | ClienteGemini:
    """Instancia el cliente correspondiente al proveedor activo (Gemini o Groq)."""
    if configuracion.proveedor_activo() == "gemini":
        return ClienteGemini(configuracion)
    return ClienteGroq(configuracion)
