"""Política comercial determinista para el patrón Human-in-the-Loop (09-HITL).

Evalúa en código Python (fuera del prompt del LLM) si una mutación de precios
puede ejecutarse automáticamente o debe pausarse para aprobación humana.
"""

from __future__ import annotations

from enum import Enum
import json
from pathlib import Path
from typing import Any

from src.data.conexion import asegurar_esquema_productos
from src.data.inventario import productos_en_base


class Nivel(Enum):
    """Niveles de riesgo asignados por la política a cada llamada de herramienta."""

    AUTOMATICO = "automático"  # Lecturas y simulaciones
    NOTIFICAR = "notificar"    # Mutaciones menores dentro de todos los umbrales
    APROBAR = "aprobar"        # Mutaciones de alto riesgo o herramientas desconocidas


HERRAMIENTAS_DE_LECTURA = {
    "clasificar_intencion_tienda",
    "consultar_productos_por_filtro",
    "simular_impacto_descuento",
}


class PoliticaPrecios:
    """Evalúa reglas financieras de `politica_comercial.json` y recuerda rechazos."""

    def __init__(self, ruta_politica: str | Path) -> None:
        self.ruta_politica = Path(ruta_politica)
        self.reglas = self._cargar_reglas()
        self._skus_rechazados: set[str] = set()

    def _cargar_reglas(self) -> dict[str, float]:
        por_defecto = {
            "descuento_automatico_maximo_porcentaje": 10.0,
            "cantidad_maxima_productos_automaticos": 2,
            "margen_minimo_permitido_porcentaje": 15.0,
            "monto_impacto_maximo_automatico": 200.0,
        }
        if self.ruta_politica.is_file():
            cargadas = json.loads(self.ruta_politica.read_text(encoding="utf-8"))
            por_defecto.update({k: float(v) for k, v in cargadas.items()})
        return por_defecto

    def evaluar_requiere_aprobacion(self, simulacion: dict[str, Any]) -> tuple[bool, list[str]]:
        """Evalúa si la simulación financiera viola algún umbral automático."""
        motivos: list[str] = []

        max_descuento = float(self.reglas["descuento_automatico_maximo_porcentaje"])
        max_productos = int(self.reglas["cantidad_maxima_productos_automaticos"])
        min_margen = float(self.reglas["margen_minimo_permitido_porcentaje"])
        max_impacto = float(self.reglas["monto_impacto_maximo_automatico"])

        porcentaje_max = float(simulacion.get("porcentaje_descuento", 0.0))
        productos = simulacion.get("productos") or simulacion.get("resumen_cambios") or []
        cantidad = int(simulacion.get("cantidad_productos", len(productos)))
        impacto = float(simulacion.get("impacto_financiero_total", 0.0))

        # Verificar también el porcentaje máximo por producto si vienen descuentos variados
        for prod in productos:
            pct_prod = float(prod.get("porcentaje_descuento", porcentaje_max))
            if pct_prod > porcentaje_max:
                porcentaje_max = pct_prod

        if porcentaje_max > max_descuento:
            motivos.append(
                f"Descuento propuesto ({porcentaje_max:.1f}%) supera el máximo automático ({max_descuento:.1f}%)"
            )

        if cantidad > max_productos:
            motivos.append(
                f"Cantidad de productos afectados ({cantidad}) supera el máximo automático ({max_productos})"
            )

        for prod in productos:
            margen = float(prod.get("margen_porcentual", prod.get("margen_nuevo", 100.0)))
            if margen < min_margen:
                nombre = prod.get("nombre") or prod.get("sku")
                motivos.append(
                    f"Margen resultante de '{nombre}' ({margen:.1f}%) inferior al mínimo ({min_margen:.1f}%)"
                )

        if impacto > max_impacto:
            motivos.append(
                f"Impacto financiero total (${impacto:.2f}) supera el límite automático (${max_impacto:.2f})"
            )

        for prod in productos:
            sku = str(prod.get("sku") or "")
            if sku and sku in self._skus_rechazados:
                motivos.append(
                    f"El producto '{sku}' tuvo un cambio rechazado recientemente y requiere revisión humana"
                )

        return (len(motivos) > 0, motivos)

    def construir_simulacion_desde_modificaciones(
        self, lista_modificaciones: list[dict[str, Any]]
    ) -> dict[str, Any]:
        """Calcula el impacto real en BD de `aplicar_cambio_precios` antes de ejecutarlo."""
        asegurar_esquema_productos()
        catalogo = {p["sku"]: p for p in productos_en_base()}

        productos_sim: list[dict[str, Any]] = []
        impacto_total = 0.0
        max_descuento_aplicado = 0.0
        margen_minimo_res = 100.0
        min_margen_regla = float(self.reglas["margen_minimo_permitido_porcentaje"])

        for mod in lista_modificaciones:
            sku = str(mod.get("sku") or "").strip()
            prod = catalogo.get(sku)
            if prod is None:
                # Si el SKU no existe, dejamos que la herramienta devuelva el error al LLM
                continue

            precio_actual = round(float(prod["precio"]), 2)
            costo = round(float(prod.get("costo_unitario") or 0.0), 2)
            stock = int(prod["stock"])

            if "precio_nuevo" in mod and mod["precio_nuevo"] is not None:
                precio_nuevo = round(float(mod["precio_nuevo"]), 2)
            elif "porcentaje_descuento" in mod and mod["porcentaje_descuento"] is not None:
                pct = float(mod["porcentaje_descuento"])
                precio_nuevo = round(precio_actual * (1.0 - pct / 100.0), 2)
            else:
                precio_nuevo = precio_actual

            descuento_pct = (
                round(((precio_actual - precio_nuevo) / precio_actual) * 100.0, 2)
                if precio_actual > 0
                else 0.0
            )
            if descuento_pct > max_descuento_aplicado:
                max_descuento_aplicado = descuento_pct

            impacto_stock = round((precio_actual - precio_nuevo) * stock, 2)
            impacto_total += max(0.0, impacto_stock)

            margen_nuevo = (
                round(((precio_nuevo - costo) / precio_nuevo) * 100.0, 2)
                if precio_nuevo > 0
                else 0.0
            )
            if margen_nuevo < margen_minimo_res:
                margen_minimo_res = margen_nuevo

            productos_sim.append(
                {
                    "sku": sku,
                    "nombre": prod["nombre"],
                    "precio_anterior": precio_actual,
                    "precio_actual": precio_actual,
                    "precio_nuevo": precio_nuevo,
                    "costo_unitario": costo,
                    "stock_actual": stock,
                    "porcentaje_descuento": descuento_pct,
                    "margen_porcentual": margen_nuevo,
                    "margen_nuevo": margen_nuevo,
                    "alerta_margen": margen_nuevo < min_margen_regla,
                    "impacto_stock": impacto_stock,
                }
            )

        return {
            "porcentaje_descuento": round(max_descuento_aplicado, 2),
            "cantidad_productos": len(productos_sim),
            "impacto_financiero_total": round(impacto_total, 2),
            "margen_minimo_resultante": round(margen_minimo_res, 2) if productos_sim else 0.0,
            "productos": productos_sim,
            "resumen_cambios": [
                {
                    "sku": p["sku"],
                    "nombre": p["nombre"],
                    "precio_actual": p["precio_actual"],
                    "precio_nuevo": p["precio_nuevo"],
                    "margen_nuevo": p["margen_nuevo"],
                    "alerta_margen": p["alerta_margen"],
                    "stock_actual": p["stock_actual"],
                }
                for p in productos_sim
            ],
        }

    def evaluar_llamada(
        self, nombre_herramienta: str, entrada: dict[str, Any]
    ) -> tuple[Nivel, list[str], dict[str, Any] | None]:
        """Determina el Nivel de riesgo, motivos de alerta y simulación para una tool call."""
        if nombre_herramienta in HERRAMIENTAS_DE_LECTURA:
            return Nivel.AUTOMATICO, [], None

        if nombre_herramienta == "aplicar_cambio_precios":
            modificaciones = entrada.get("lista_modificaciones") or []
            simulacion = self.construir_simulacion_desde_modificaciones(modificaciones)
            if not simulacion["productos"]:
                # SKU inválido o vacío: dejar que RegistroHerramientas informe el error al modelo
                return Nivel.AUTOMATICO, [], simulacion
            requiere_aprobacion, motivos = self.evaluar_requiere_aprobacion(simulacion)
            nivel = Nivel.APROBAR if requiere_aprobacion else Nivel.NOTIFICAR
            return nivel, motivos, simulacion

        if nombre_herramienta == "restaurar_precios_anteriores":
            return (
                Nivel.APROBAR,
                ["La reversión de precios anteriores modifica el catálogo activo y requiere aprobación humana"],
                {"resumen_cambios": [], "impacto_financiero_total": 0.0},
            )

        return Nivel.APROBAR, [f"La herramienta '{nombre_herramienta}' no está exenta y requiere aprobación"], None

    def recordar_rechazo(self, nombre_herramienta: str, entrada: dict[str, Any]) -> None:
        """Registra SKUs rechazados para evitar que el agente divida una oferta denegada."""
        if nombre_herramienta == "aplicar_cambio_precios":
            for mod in entrada.get("lista_modificaciones") or []:
                sku = str(mod.get("sku") or "").strip()
                if sku:
                    self._skus_rechazados.add(sku)
