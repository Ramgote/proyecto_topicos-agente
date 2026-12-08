"""Herramientas del Agente de Precios (Patrón 01-tool-use).

Define el catálogo cerrado de herramientas en español para consultar el inventario,
simular descuentos financieros, aplicar cambios transaccionales de precio y revertir
cambios auditados. Se conecta a la capa de datos existente sin alterarla.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
from typing import Any, Callable
import unicodedata

from src.data.conexion import asegurar_esquema_productos, transaccion
from src.data.inventario import productos_en_base

from .auditoria_precios import AuditoriaPrecios


def _normalizar_texto(texto: str) -> str:
    """Minúsculas sin tildes para búsquedas tolerantes en categorías y nombres."""
    nfkd = unicodedata.normalize("NFKD", str(texto or "").strip().lower())
    return "".join(c for c in nfkd if not unicodedata.combining(c))


@dataclass
class Herramienta:
    """Función Python descrita con su contrato JSON para el LLM."""

    nombre: str
    descripcion: str
    funcion: Callable[..., Any]
    parametros: dict[str, dict[str, Any]] = field(default_factory=dict)
    requeridos: list[str] | None = None

    def a_api(self) -> dict[str, Any]:
        """Devuelve la definición en formato Chat Completions `tools`."""
        requeridos = self.requeridos if self.requeridos is not None else list(self.parametros)
        return {
            "type": "function",
            "function": {
                "name": self.nombre,
                "description": self.descripcion,
                "parameters": {
                    "type": "object",
                    "properties": self.parametros,
                    "required": requeridos,
                    "additionalProperties": False,
                },
            },
        }

    def ejecutar(self, entrada: dict[str, Any]) -> str:
        """Ejecuta la función Python con los argumentos del modelo y serializa a JSON."""
        resultado = self.funcion(**entrada)
        if isinstance(resultado, str):
            return resultado
        return json.dumps(resultado, ensure_ascii=False, default=str)


class RegistroHerramientas:
    """Catálogo cerrado de herramientas disponibles para el agente."""

    def __init__(self, herramientas: list[Herramienta]) -> None:
        self._por_nombre = {h.nombre: h for h in herramientas}

    def __contains__(self, nombre: str) -> bool:
        return nombre in self._por_nombre

    def nombres(self) -> list[str]:
        return list(self._por_nombre)

    def a_api(self) -> list[dict[str, Any]]:
        return [h.a_api() for h in self._por_nombre.values()]

    def ejecutar(self, nombre: str, entrada: dict[str, Any]) -> tuple[str, bool]:
        """Ejecuta una herramienta y captura excepciones como error legible para el modelo."""
        herramienta = self._por_nombre.get(nombre)
        if herramienta is None:
            disponibles = ", ".join(self._por_nombre)
            return f"La herramienta '{nombre}' no existe. Disponibles: {disponibles}.", True
        try:
            return herramienta.ejecutar(entrada), False
        except Exception as error:
            return f"Error al ejecutar {nombre}: {type(error).__name__}: {error}", True


# ------------------------------------------------------------------------------
# Implementaciones de negocio de las 4 herramientas
# ------------------------------------------------------------------------------

def _cargar_margen_minimo(ruta_politica: Path | None) -> float:
    if ruta_politica and ruta_politica.is_file():
        datos = json.loads(ruta_politica.read_text(encoding="utf-8"))
        return float(datos.get("margen_minimo_permitido_porcentaje", 15.0))
    return 15.0


def consultar_productos_por_filtro(
    categoria: str | None = None,
    stock_minimo: int | None = None,
    nombre_parcial: str | None = None,
) -> list[dict[str, Any]]:
    """Busca productos en la base según categoría, stock mínimo o nombre parcial."""
    asegurar_esquema_productos()
    productos = productos_en_base()

    cat_norm = _normalizar_texto(categoria) if categoria else ""
    nom_norm = _normalizar_texto(nombre_parcial) if nombre_parcial else ""

    filtrados: list[dict[str, Any]] = []
    for p in productos:
        if cat_norm and cat_norm not in _normalizar_texto(p["categoria"]):
            continue
        if nom_norm and nom_norm not in _normalizar_texto(p["nombre"]):
            continue
        if stock_minimo is not None and int(p["stock"]) < int(stock_minimo):
            continue

        precio = float(p["precio"])
        costo = float(p.get("costo_unitario") or 0.0)
        margen_actual = round(((precio - costo) / precio) * 100.0, 2) if precio > 0 else 0.0
        filtrados.append(
            {
                "sku": p["sku"],
                "nombre": p["nombre"],
                "categoria": p["categoria"],
                "talla": p.get("talla"),
                "color": p.get("color"),
                "precio_actual": round(precio, 2),
                "costo_unitario": round(costo, 2),
                "margen_actual_porcentaje": margen_actual,
                "stock_actual": int(p["stock"]),
            }
        )
    return filtrados


def simular_impacto_descuento(
    skus_productos: list[str],
    porcentaje_descuento: float,
    ruta_politica: Path | None = None,
) -> dict[str, Any]:
    """Simula precios nuevos, márgenes resultantes e impacto total sobre stock."""
    if not skus_productos:
        raise ValueError("Debes indicar al menos un SKU en skus_productos.")
    porcentaje = float(porcentaje_descuento)
    if porcentaje <= 0 or porcentaje >= 100:
        raise ValueError("El porcentaje_descuento debe ser mayor a 0 y menor a 100.")

    asegurar_esquema_productos()
    catalogo = {p["sku"]: p for p in productos_en_base()}
    margen_minimo = _cargar_margen_minimo(ruta_politica)

    skus_unicos = list(dict.fromkeys(str(s).strip() for s in skus_productos if str(s).strip()))
    faltantes = [s for s in skus_unicos if s not in catalogo]
    if faltantes:
        raise ValueError(f"No se encontraron los SKU en la base de datos: {', '.join(faltantes)}")

    resultados_productos: list[dict[str, Any]] = []
    impacto_total = 0.0
    margen_min_resultante = 100.0

    for sku in skus_unicos:
        p = catalogo[sku]
        precio_anterior = round(float(p["precio"]), 2)
        costo = round(float(p.get("costo_unitario") or 0.0), 2)
        stock = int(p["stock"])

        precio_nuevo = round(precio_anterior * (1.0 - porcentaje / 100.0), 2)
        descuento_unitario = round(precio_anterior - precio_nuevo, 2)
        impacto_stock = round(descuento_unitario * stock, 2)
        margen_porcentual = (
            round(((precio_nuevo - costo) / precio_nuevo) * 100.0, 2)
            if precio_nuevo > 0
            else 0.0
        )
        alerta_margen = margen_porcentual < margen_minimo

        impacto_total += impacto_stock
        if margen_porcentual < margen_min_resultante:
            margen_min_resultante = margen_porcentual

        resultados_productos.append(
            {
                "sku": sku,
                "nombre": p["nombre"],
                "categoria": p["categoria"],
                "stock_actual": stock,
                "costo_unitario": costo,
                "precio_anterior": precio_anterior,
                "precio_nuevo": precio_nuevo,
                "descuento_unitario": descuento_unitario,
                "margen_porcentual": margen_porcentual,
                "alerta_margen": alerta_margen,
                "impacto_stock": impacto_stock,
            }
        )

    return {
        "porcentaje_descuento": round(porcentaje, 2),
        "cantidad_productos": len(resultados_productos),
        "impacto_financiero_total": round(impacto_total, 2),
        "margen_minimo_resultante": round(margen_min_resultante, 2),
        "margen_minimo_permitido": margen_minimo,
        "productos": resultados_productos,
        "resumen_cambios": [
            {
                "sku": item["sku"],
                "nombre": item["nombre"],
                "precio_actual": item["precio_anterior"],
                "precio_nuevo": item["precio_nuevo"],
                "margen_nuevo": item["margen_porcentual"],
                "alerta_margen": item["alerta_margen"],
                "stock_actual": item["stock_actual"],
            }
            for item in resultados_productos
        ],
    }


def aplicar_cambio_precios(
    lista_modificaciones: list[dict[str, Any]],
    motivo: str,
) -> dict[str, Any]:
    """Ejecuta UPDATE transaccional de precios para uno o más SKUs."""
    if not lista_modificaciones:
        raise ValueError("lista_modificaciones no puede estar vacía.")
    if not str(motivo or "").strip():
        raise ValueError("Debes proporcionar un motivo para aplicar el cambio de precios.")

    asegurar_esquema_productos()
    catalogo = {p["sku"]: p for p in productos_en_base()}

    actualizaciones: list[tuple[float, str]] = []
    afectados: list[dict[str, Any]] = []

    for mod in lista_modificaciones:
        sku = str(mod.get("sku") or "").strip()
        if not sku or sku not in catalogo:
            raise ValueError(f"El SKU '{sku}' no existe en la base de datos.")
        p = catalogo[sku]
        precio_anterior = round(float(p["precio"]), 2)

        if "precio_nuevo" in mod and mod["precio_nuevo"] is not None:
            precio_nuevo = round(float(mod["precio_nuevo"]), 2)
        elif "porcentaje_descuento" in mod and mod["porcentaje_descuento"] is not None:
            pct = float(mod["porcentaje_descuento"])
            precio_nuevo = round(precio_anterior * (1.0 - pct / 100.0), 2)
        else:
            raise ValueError(f"Falta precio_nuevo o porcentaje_descuento para el SKU '{sku}'.")

        if precio_nuevo < 0:
            raise ValueError(f"El precio_nuevo para '{sku}' no puede ser negativo.")

        actualizaciones.append((precio_nuevo, sku))
        afectados.append(
            {
                "sku": sku,
                "nombre": p["nombre"],
                "precio_anterior": precio_anterior,
                "precio_nuevo": precio_nuevo,
                "costo_unitario": round(float(p.get("costo_unitario") or 0.0), 2),
                "stock_actual": int(p["stock"]),
            }
        )

    with transaccion() as t:
        t.ejecutar_muchos("UPDATE productos SET precio = ? WHERE sku = ?", actualizaciones)

    return {
        "estado": "actualizado",
        "motivo": motivo,
        "total_actualizados": len(afectados),
        "productos_afectados": afectados,
    }


def clasificar_intencion_tienda(texto: str) -> dict[str, Any]:
    """Invoca el servicio de predicción del primer parcial (`src.models.predict.predecir`).

    Expone el clasificador TF-IDF + Regresión Logística + detector OOD como herramienta
    del agente para clasificar la intención, medir confianza y detectar consultas fuera
    de dominio (OOD). Si el modelo no está disponible, lanza RuntimeError para que el
    registro devuelva el error controlado al LLM y se informe claramente al usuario.
    """
    consulta = str(texto or "").strip()
    if not consulta:
        raise ValueError("El texto a clasificar no puede estar vacío.")

    try:
        from src.models.predict import predecir
        resultado = predecir(consulta)
    except Exception as exc:
        raise RuntimeError(f"Servicio de predicción del primer parcial no disponible: {exc}") from exc

    if isinstance(resultado, dict) and resultado.get("error"):
        raise RuntimeError(f"Error en el servicio de predicción: {resultado['error']}")

    return {
        "texto": resultado.get("texto", consulta),
        "intencion": resultado.get("intencion"),
        "intencion_detectada": resultado.get("intencion_detectada"),
        "probabilidad": resultado.get("probabilidad"),
        "umbral": resultado.get("umbral"),
        "confianza_suficiente": resultado.get("confianza_suficiente"),
        "top3": resultado.get("top3", []),
    }


def restaurar_precios_anteriores(
    id_auditoria: str,
    auditoria: AuditoriaPrecios,
) -> dict[str, Any]:
    """Revierte los precios anteriores de un cambio registrado en auditoría."""
    registro = auditoria.buscar_por_id(id_auditoria)
    if registro is None:
        raise ValueError(f"No existe el registro de auditoría '{id_auditoria}'.")

    afectados_previos = registro.get("productos_afectados") or []
    if not afectados_previos:
        raise ValueError(f"El registro '{id_auditoria}' no contiene productos para restaurar.")

    modificaciones = [
        {"sku": item["sku"], "precio_nuevo": item["precio_anterior"]}
        for item in afectados_previos
        if "sku" in item and "precio_anterior" in item
    ]
    resultado = aplicar_cambio_precios(
        lista_modificaciones=modificaciones,
        motivo=f"Reversión del cambio auditado {id_auditoria}",
    )
    resultado["id_auditoria_revertida"] = id_auditoria
    return resultado


def crear_registro_herramientas(
    auditoria: AuditoriaPrecios,
    ruta_politica: Path | None = None,
) -> RegistroHerramientas:
    """Construye el RegistroHerramientas con las 5 herramientas del dominio."""
    return RegistroHerramientas(
        [
            Herramienta(
                nombre="clasificar_intencion_tienda",
                descripcion=(
                    "Consulta el modelo de clasificación de intenciones y detector fuera de dominio (OOD) "
                    "del primer parcial sobre la solicitud del usuario. Úsala al inicio para obtener la "
                    "intención detectada, probabilidad y si está dentro del dominio de la tienda."
                ),
                funcion=clasificar_intencion_tienda,
                parametros={
                    "texto": {
                        "type": "string",
                        "description": "Texto exacto de la consulta o solicitud del usuario a clasificar.",
                    }
                },
                requeridos=["texto"],
            ),
            Herramienta(
                nombre="consultar_productos_por_filtro",
                descripcion=(
                    "Busca productos reales del inventario por categoría, nivel mínimo de stock "
                    "o nombre parcial. Úsala siempre antes de simular o proponer descuentos."
                ),
                funcion=consultar_productos_por_filtro,
                parametros={
                    "categoria": {
                        "type": ["string", "null"],
                        "description": "Categoría de prenda (ej. 'pantalones', 'poleras', 'abrigos') o null.",
                    },
                    "stock_minimo": {
                        "type": ["integer", "null"],
                        "description": "Stock mínimo para filtrar productos con exceso de inventario, o null.",
                    },
                    "nombre_parcial": {
                        "type": ["string", "null"],
                        "description": "Texto parcial del nombre del producto (ej. 'Jean') o null.",
                    },
                },
                requeridos=[],
            ),
            Herramienta(
                nombre="simular_impacto_descuento",
                descripcion=(
                    "Calcula sin modificar la base de datos los precios nuevos, márgenes resultantes "
                    "e impacto financiero total en inventario al aplicar un porcentaje de descuento."
                ),
                funcion=lambda skus_productos, porcentaje_descuento: simular_impacto_descuento(
                    skus_productos=skus_productos,
                    porcentaje_descuento=porcentaje_descuento,
                    ruta_politica=ruta_politica,
                ),
                parametros={
                    "skus_productos": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Lista exacta de códigos SKU a simular.",
                    },
                    "porcentaje_descuento": {
                        "type": "number",
                        "description": "Porcentaje de descuento a simular (ej. 15.0 para 15%).",
                    },
                },
                requeridos=["skus_productos", "porcentaje_descuento"],
            ),
            Herramienta(
                nombre="aplicar_cambio_precios",
                descripcion=(
                    "Aplica en la base de datos nuevos precios a una lista de SKUs. "
                    "Operación crítica sujeta a política comercial y aprobación humana si supera umbrales."
                ),
                funcion=aplicar_cambio_precios,
                parametros={
                    "lista_modificaciones": {
                        "type": "array",
                        "description": "Lista de objetos con 'sku' y 'precio_nuevo' (o 'porcentaje_descuento').",
                        "items": {
                            "type": "object",
                            "properties": {
                                "sku": {"type": "string"},
                                "precio_nuevo": {"type": "number"},
                            },
                            "required": ["sku", "precio_nuevo"],
                        },
                    },
                    "motivo": {
                        "type": "string",
                        "description": "Justificación comercial de la promoción o ajuste de precios.",
                    },
                },
                requeridos=["lista_modificaciones", "motivo"],
            ),
            Herramienta(
                nombre="restaurar_precios_anteriores",
                descripcion=(
                    "Revierte un cambio de precios previo utilizando el id_auditoria registrado. "
                    "Operación crítica sujeta a aprobación humana."
                ),
                funcion=lambda id_auditoria: restaurar_precios_anteriores(
                    id_auditoria=id_auditoria,
                    auditoria=auditoria,
                ),
                parametros={
                    "id_auditoria": {
                        "type": "string",
                        "description": "Identificador de auditoría (ej. 'aud-1a2b3c4d') a revertir.",
                    }
                },
                requeridos=["id_auditoria"],
            ),
        ]
    )
