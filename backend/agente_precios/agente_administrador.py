"""Orquestador principal del Agente de Administración de Precios (Tool-Use + HITL).

Coordina el ciclo autónomo contra Groq, la evaluación determinista de políticas,
la pausa duradera con punto de control y la reanudación tras decisión humana.
"""

from __future__ import annotations

import json
from typing import Any

from src.data.inventario import productos_en_base

from .auditoria_precios import AuditoriaPrecios
from .cliente_llm import (
    RespuestaLLM,
    crear_cliente_llm,
    mensaje_asistente_api,
    mensaje_herramienta_api,
)
from .configuracion import ConfiguracionAgente, cargar_configuracion
from .herramientas_precios import RegistroHerramientas, crear_registro_herramientas
from .politica_precios import Nivel, PoliticaPrecios
from .puerta_humana import DecisionHumana, LlamadaPendiente, PuertaDiferida, PuertaHumana
from .punto_control import PuntoControlPrecios
from .traza_agente import TrazaAgente


PROMPT_SISTEMA = """Eres el Agente Administrador de Precios, Ofertas y Descuentos de la tienda de ropa Aura Boutique.
Responde siempre en español, de forma clara, ejecutiva y honesta.

Reglas de operación obligatorias:
1. En el flujo principal, llama primero a `clasificar_intencion_tienda` con la solicitud del usuario para obtener la clasificación real (intención, probabilidad y validación de dominio OOD) del modelo del primer parcial.
2. Decide según la solicitud y el resultado de `clasificar_intencion_tienda`:
   - Si `clasificar_intencion_tienda` falla con error técnico, informa claramente al usuario que el servicio de predicción no está disponible en este momento y no inventes resultados.
   - Si la solicitud es ajena al dominio de la tienda de ropa (ej. deportes, clima, cocina, programación, medicina) y el modelo la rechaza como `no_entendido`, responde explicando con claridad que está fuera del alcance del agente.
   - Si la solicitud pertenece a la tienda o administración de precios pero faltan datos indispensables para actuar (ej. pide aplicar un descuento sin indicar el porcentaje ni los productos/categoría), pide amablemente la información faltante sin inventar valores ni modificar la base de datos.
   - Si es una consulta informativa sobre stock o precios del catálogo, consulta `consultar_productos_por_filtro` y responde apoyándote en el resultado real del clasificador y el inventario.
   - Si es una orden completa de ajuste o descuento de precios:
     a) Usa `consultar_productos_por_filtro` para conocer SKU exactos, precios actuales, costos y stock.
     b) Usa `simular_impacto_descuento` para verificar precios nuevos, márgenes e impacto financiero.
     c) Invoca `aplicar_cambio_precios` pasando en `lista_modificaciones` los objetos `{"sku": "...", "precio_nuevo": ...}` y un `motivo` claro.
3. Algunas acciones de alto impacto serán interceptadas automáticamente por la política comercial para aprobación humana (HITL). Si una acción es rechazada por un supervisor, acata el rechazo, no intentes dividir ni esquivar el cambio y comunícalo claramente.
"""


class ErrorSolicitudNoPendiente(ValueError):
    """La solicitud indicada no existe o ya fue resuelta anteriormente."""


class AgenteAdministradorPrecios:
    """Orquestador del ciclo Tool-Use + Human-in-the-Loop."""

    def __init__(
        self,
        configuracion: ConfiguracionAgente | None = None,
        cliente: Any | None = None,
        politica: PoliticaPrecios | None = None,
        punto_control: PuntoControlPrecios | None = None,
        auditoria: AuditoriaPrecios | None = None,
        puerta: PuertaHumana | None = None,
        registro: RegistroHerramientas | None = None,
    ) -> None:
        self.configuracion = configuracion or cargar_configuracion(requerir_api_key=False)
        self.cliente = cliente or crear_cliente_llm(self.configuracion)
        self.auditoria = auditoria or AuditoriaPrecios(self.configuracion.ruta_auditoria)
        self.politica = politica or PoliticaPrecios(self.configuracion.ruta_politica)
        self.punto_control = punto_control or PuntoControlPrecios(
            self.configuracion.directorio_puntos_control
        )
        self.puerta = puerta or PuertaDiferida()
        self.registro = registro or crear_registro_herramientas(
            auditoria=self.auditoria,
            ruta_politica=self.configuracion.ruta_politica,
        )

    def consultar(self, mensaje: str, sesion_id: str = "default") -> dict[str, Any]:
        """Atiende una instrucción del administrador ejecutando herramientas hasta responder o pausar."""
        traza = TrazaAgente()
        traza.registrar_entrada(mensaje)
        mensajes: list[dict[str, Any]] = [{"role": "user", "content": mensaje}]
        return self._ejecutar_bucle(
            mensajes=mensajes,
            traza=traza,
            sesion_id=sesion_id,
            usuario_solicitante=sesion_id,
        )

    def reanudar(self, id_solicitud: str, decision: DecisionHumana) -> dict[str, Any]:
        """Retoma una solicitud pausada aplicando APROBAR, RECHAZAR o MODIFICAR_Y_APROBAR."""
        estado_guardado = self.punto_control.cargar(id_solicitud)
        if estado_guardado.get("estado") != "PENDIENTE_APROBACION":
            raise ErrorSolicitudNoPendiente(
                f"La solicitud '{id_solicitud}' ya fue resuelta con estado '{estado_guardado.get('estado')}'."
            )

        traza = TrazaAgente()
        traza.herramientas_invocadas = list(estado_guardado.get("traza_herramientas") or [])
        mensajes = list(estado_guardado["mensajes"])
        resultados_listos = list(estado_guardado.get("resultados_listos") or [])
        pendientes = [
            LlamadaPendiente.desde_dict(item) for item in estado_guardado["llamadas_pendientes"]
        ]
        primera, resto = pendientes[0], pendientes[1:]
        motivos_alerta = list(estado_guardado.get("motivos_alerta") or [])
        sesion_id = str(estado_guardado.get("sesion_id") or "default")

        mensaje_tool, registro_auditoria = self._aplicar_decision_humana(
            llamada=primera,
            decision=decision,
            id_solicitud=id_solicitud,
            motivos_alerta=motivos_alerta,
            usuario_solicitante=sesion_id,
            traza=traza,
        )
        resultados_listos.append(mensaje_tool)

        estado_final_pc = "RECHAZADO" if decision.decision == "RECHAZAR" else "APROBADO"
        self.punto_control.marcar_resuelto(
            id_solicitud=id_solicitud,
            nuevo_estado=estado_final_pc,
            resolucion={
                "decision": decision.decision,
                "supervisor": decision.supervisor,
                "comentario": decision.comentario or "",
                "porcentaje_ajustado": decision.porcentaje_ajustado,
                "auditoria_id": registro_auditoria["id_auditoria"],
            },
        )

        # Atender cualquier llamada pendiente restante del mismo turno
        if resto:
            pausa_adicional = self._procesar_lote_llamadas(
                llamadas=resto,
                resultados_turno=resultados_listos,
                mensajes=mensajes,
                traza=traza,
                sesion_id=sesion_id,
            )
            if pausa_adicional is not None:
                return pausa_adicional

        mensajes.extend(resultados_listos)

        # Intentar que el LLM redacte la respuesta final amigable tras aplicar la decisión
        respuesta_texto = self._generar_cierre_post_decision(
            mensajes=mensajes,
            traza=traza,
            decision=decision,
            estado_final=estado_final_pc,
        )

        return {
            "estado": estado_final_pc,
            "respuesta_texto": respuesta_texto,
            "auditoria_id": registro_auditoria["id_auditoria"],
            "id_solicitud": id_solicitud,
        }

    # ------------------------------------------------------------------ #
    # Bucle Tool-Use y control HITL
    # ------------------------------------------------------------------ #
    def _ejecutar_bucle(
        self,
        mensajes: list[dict[str, Any]],
        traza: TrazaAgente,
        sesion_id: str,
        usuario_solicitante: str,
    ) -> dict[str, Any]:
        herramientas_api = self.registro.a_api()

        for paso in range(1, self.configuracion.max_pasos + 1):
            respuesta: RespuestaLLM = self.cliente.completar(
                mensajes=mensajes,
                sistema=PROMPT_SISTEMA,
                herramientas=herramientas_api,
            )
            for p in respuesta.pensamientos:
                traza.registrar_pensamiento(p)

            mensajes.append(mensaje_asistente_api(respuesta))

            if not respuesta.requiere_herramientas:
                texto_final = respuesta.texto or "Operación finalizada."
                traza.ruta_seleccionada = self._determinar_ruta(traza, estado="COMPLETADO")
                self._persistir_traza(traza, sesion_id, "COMPLETADO", texto_final)
                return {
                    "estado": "COMPLETADO",
                    "respuesta_texto": texto_final,
                    "ruta_seleccionada": traza.ruta_seleccionada,
                    "traza_herramientas": traza.herramientas_invocadas,
                    "registro_ejecucion": traza.exportar_registro(),
                    "datos_estructurados": traza.resultados_estructurados,
                    "solicitud_aprobacion": None,
                }

            llamadas = [
                LlamadaPendiente(id=c.id, nombre=c.nombre, entrada=dict(c.entrada))
                for c in respuesta.llamadas
            ]
            resultados_turno: list[dict[str, Any]] = []
            pausa = self._procesar_lote_llamadas(
                llamadas=llamadas,
                resultados_turno=resultados_turno,
                mensajes=mensajes,
                traza=traza,
                sesion_id=sesion_id,
                usuario_solicitante=usuario_solicitante,
            )
            if pausa is not None:
                return pausa

            mensajes.extend(resultados_turno)

        traza.registrar_nota("Tope", f"Se alcanzó el límite de {self.configuracion.max_pasos} pasos.")
        traza.ruta_seleccionada = "tope_pasos"
        texto_tope = (
            f"Se alcanzó el límite máximo de {self.configuracion.max_pasos} pasos "
            "sin completar la respuesta. Intenta acotar la solicitud."
        )
        self._persistir_traza(traza, sesion_id, "COMPLETADO", texto_tope)
        return {
            "estado": "COMPLETADO",
            "respuesta_texto": texto_tope,
            "ruta_seleccionada": traza.ruta_seleccionada,
            "traza_herramientas": traza.herramientas_invocadas,
            "registro_ejecucion": traza.exportar_registro(),
            "datos_estructurados": traza.resultados_estructurados,
            "solicitud_aprobacion": None,
        }

    def _procesar_lote_llamadas(
        self,
        llamadas: list[LlamadaPendiente],
        resultados_turno: list[dict[str, Any]],
        mensajes: list[dict[str, Any]],
        traza: TrazaAgente,
        sesion_id: str,
        usuario_solicitante: str = "admin",
    ) -> dict[str, Any] | None:
        """Evalúa cada llamada contra `politica_precios`. Pausa si requiere HITL diferido."""
        for i, llamada in enumerate(llamadas):
            nivel, motivos, simulacion = self.politica.evaluar_llamada(
                llamada.nombre, llamada.entrada
            )
            traza.registrar_accion(llamada.nombre, llamada.entrada, nivel.value)

            if nivel is not Nivel.APROBAR:
                contenido, es_error = self.registro.ejecutar(llamada.nombre, llamada.entrada)
                traza.registrar_observacion(llamada.nombre, contenido, es_error)
                if nivel is Nivel.NOTIFICAR and not es_error:
                    datos_exec = self._parsear_json_seguro(contenido)
                    self.auditoria.registrar(
                        "ejecucion_automatica",
                        usuario_solicitante=usuario_solicitante,
                        supervisor_aprobador="politica_automatica",
                        decision="EJECUCION_AUTOMATICA",
                        motivo=str(llamada.entrada.get("motivo") or ""),
                        productos_afectados=datos_exec.get("productos_afectados") or [],
                        razones_politica=[],
                        comentario="Dentro de los umbrales automáticos de política comercial.",
                    )
                resultados_turno.append(mensaje_herramienta_api(llamada.id, contenido))
                continue

            # Requiere aprobación humana
            decision = self.puerta.pedir(
                llamada,
                {"motivos_alerta": motivos, "simulacion": simulacion or {}},
            )
            if decision is None:
                sim = simulacion or {"resumen_cambios": [], "impacto_financiero_total": 0.0}
                pc = self.punto_control.guardar_punto_control(
                    sesion_id=sesion_id,
                    mensajes=mensajes,
                    resultados_listos=resultados_turno,
                    llamadas_pendientes=[c.a_dict() for c in llamadas[i:]],
                    simulacion=sim,
                    motivos_alerta=motivos,
                    traza_herramientas=traza.herramientas_invocadas,
                )
                self.auditoria.registrar(
                    "pausa_hitl",
                    id_solicitud=pc["id_solicitud"],
                    usuario_solicitante=usuario_solicitante,
                    supervisor_aprobador="pendiente",
                    decision="PENDIENTE_APROBACION",
                    motivo=str(llamada.entrada.get("motivo") or ""),
                    productos_afectados=sim.get("resumen_cambios") or [],
                    razones_politica=motivos,
                )
                traza.ruta_seleccionada = "pausa_hitl"
                texto_pausa = (
                    "La operación propuesta requiere aprobación de un supervisor debido a las "
                    "reglas de política comercial. Revisa la tarjeta de simulación para aprobar, "
                    "ajustar el porcentaje o rechazar."
                )
                self._persistir_traza(traza, sesion_id, "PENDIENTE_APROBACION", texto_pausa)
                return {
                    "estado": "PENDIENTE_APROBACION",
                    "respuesta_texto": texto_pausa,
                    "ruta_seleccionada": traza.ruta_seleccionada,
                    "traza_herramientas": traza.herramientas_invocadas,
                    "registro_ejecucion": traza.exportar_registro(),
                    "datos_estructurados": traza.resultados_estructurados,
                    "solicitud_aprobacion": {
                        "id_solicitud": pc["id_solicitud"],
                        "motivos_alerta": motivos,
                        "resumen_cambios": sim.get("resumen_cambios") or [],
                        "impacto_financiero_total": float(
                            sim.get("impacto_financiero_total") or 0.0
                        ),
                    },
                }

            # Puerta síncrona (por ejemplo en tests con PuertaFija)
            msg_tool, _ = self._aplicar_decision_humana(
                llamada=llamada,
                decision=decision,
                id_solicitud=None,
                motivos_alerta=motivos,
                usuario_solicitante=usuario_solicitante,
                traza=traza,
            )
            resultados_turno.append(msg_tool)

        return None

    def _aplicar_decision_humana(
        self,
        llamada: LlamadaPendiente,
        decision: DecisionHumana,
        id_solicitud: str | None,
        motivos_alerta: list[str],
        usuario_solicitante: str,
        traza: TrazaAgente,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Ejecuta o rechaza la llamada interceptada según la decisión humana."""
        if decision.decision == "RECHAZAR":
            self.politica.recordar_rechazo(llamada.nombre, llamada.entrada)
            motivo_rechazo = decision.comentario or "Sin motivo especificado"
            registro_aud = self.auditoria.registrar(
                "decision_humana",
                id_solicitud=id_solicitud,
                usuario_solicitante=usuario_solicitante,
                supervisor_aprobador=decision.supervisor,
                decision="RECHAZADO",
                motivo=str(llamada.entrada.get("motivo") or ""),
                productos_afectados=llamada.entrada.get("lista_modificaciones") or [],
                razones_politica=motivos_alerta,
                comentario=motivo_rechazo,
            )
            texto_rechazo = (
                f"El supervisor ({decision.supervisor}) RECHAZÓ la operación '{llamada.nombre}'. "
                f"Motivo: {motivo_rechazo}. No la intentes de nuevo ni la dividas."
            )
            traza.registrar_observacion(llamada.nombre, texto_rechazo, es_error=False)
            return mensaje_herramienta_api(llamada.id, texto_rechazo), registro_aud

        entrada_efectiva = dict(llamada.entrada)
        if decision.decision == "MODIFICAR_Y_APROBAR" and llamada.nombre == "aplicar_cambio_precios":
            entrada_efectiva = self._recalcular_entrada_con_porcentaje(
                entrada_efectiva, float(decision.porcentaje_ajustado)
            )
            motivo_original = str(entrada_efectiva.get("motivo") or "Ajuste promocional")
            entrada_efectiva["motivo"] = (
                f"{motivo_original} (Ajustado al {decision.porcentaje_ajustado}% por {decision.supervisor})"
            )

        contenido, es_error = self.registro.ejecutar(llamada.nombre, entrada_efectiva)
        traza.registrar_observacion(llamada.nombre, contenido, es_error)
        datos_exec = self._parsear_json_seguro(contenido)

        registro_aud = self.auditoria.registrar(
            "decision_humana",
            id_solicitud=id_solicitud,
            usuario_solicitante=usuario_solicitante,
            supervisor_aprobador=decision.supervisor,
            decision="MODIFICADO_Y_APROBADO" if decision.decision == "MODIFICAR_Y_APROBAR" else "APROBADO",
            motivo=str(entrada_efectiva.get("motivo") or ""),
            productos_afectados=datos_exec.get("productos_afectados") or [],
            razones_politica=motivos_alerta,
            comentario=decision.comentario or "",
        )

        prefijo = (
            f"Operación modificada (descuento ajustado al {decision.porcentaje_ajustado}%) y aprobada "
            if decision.decision == "MODIFICAR_Y_APROBAR"
            else "Operación aprobada "
        )
        texto_resultado = (
            f"{prefijo}por {decision.supervisor} (Auditoría: {registro_aud['id_auditoria']}). "
            f"Resultado: {contenido}"
        )
        return mensaje_herramienta_api(llamada.id, texto_resultado), registro_aud

    def _recalcular_entrada_con_porcentaje(
        self, entrada: dict[str, Any], nuevo_porcentaje: float
    ) -> dict[str, Any]:
        """Recalcula `precio_nuevo` de cada modificación usando el porcentaje ajustado."""
        catalogo = {p["sku"]: p for p in productos_en_base()}
        nuevas_mods: list[dict[str, Any]] = []
        for mod in entrada.get("lista_modificaciones") or []:
            sku = str(mod.get("sku") or "").strip()
            prod = catalogo.get(sku)
            if prod is not None:
                precio_nuevo = round(float(prod["precio"]) * (1.0 - nuevo_porcentaje / 100.0), 2)
                nuevas_mods.append({"sku": sku, "precio_nuevo": precio_nuevo})
            else:
                nuevas_mods.append({"sku": sku, "porcentaje_descuento": nuevo_porcentaje})
        return {**entrada, "lista_modificaciones": nuevas_mods}

    def _generar_cierre_post_decision(
        self,
        mensajes: list[dict[str, Any]],
        traza: TrazaAgente,
        decision: DecisionHumana,
        estado_final: str,
    ) -> str:
        """Pide al LLM el mensaje final tras reanudar; si falla o no hay key, redacta resumen claro."""
        try:
            res = self._ejecutar_bucle(
                mensajes=mensajes,
                traza=traza,
                sesion_id="reanudar",
                usuario_solicitante=decision.supervisor,
            )
            return str(res.get("respuesta_texto") or "")
        except Exception:
            if estado_final == "RECHAZADO":
                return (
                    f"La solicitud fue rechazada por {decision.supervisor}. "
                    f"Motivo: {decision.comentario or 'Sin motivo especificado'}. "
                    "No se realizaron cambios en los precios."
                )
            if decision.decision == "MODIFICAR_Y_APROBAR":
                return (
                    f"El cambio de precios fue ajustado al {decision.porcentaje_ajustado}% "
                    f"y aprobado por {decision.supervisor}. Base de datos actualizada."
                )
            return f"El cambio de precios fue aprobado por {decision.supervisor} y aplicado en la base de datos."

    @staticmethod
    def _determinar_ruta(traza: TrazaAgente, estado: str) -> str:
        """Clasifica la ruta seguida por el agente según las herramientas y errores."""
        if estado == "PENDIENTE_APROBACION":
            return "pausa_hitl"
        for ev in traza.eventos:
            if (
                ev.tipo == "observacion"
                and isinstance(ev.detalle, dict)
                and ev.detalle.get("herramienta") == "clasificar_intencion_tienda"
                and ev.detalle.get("es_error")
            ):
                return "error_servicio_prediccion"
        if "aplicar_cambio_precios" in traza.herramientas_invocadas:
            return "ejecucion_autonoma"
        if "consultar_productos_por_filtro" in traza.herramientas_invocadas:
            return "consulta_inventario_y_clasificacion"
        if "clasificar_intencion_tienda" in traza.herramientas_invocadas:
            return "clasificacion_y_respuesta_directa"
        return "respuesta_directa"

    def _persistir_traza(
        self, traza: TrazaAgente, sesion_id: str, estado: str, respuesta_texto: str
    ) -> None:
        """Guarda la traza en JSONL sin interrumpir la respuesta si falla el disco."""
        try:
            traza.guardar_jsonl(
                ruta=self.configuracion.ruta_trazas,
                sesion_id=sesion_id,
                estado=estado,
                respuesta_texto=respuesta_texto,
            )
        except Exception:
            pass

    @staticmethod
    def _parsear_json_seguro(contenido: str) -> dict[str, Any]:
        try:
            datos = json.loads(contenido)
            return datos if isinstance(datos, dict) else {}
        except Exception:
            return {}
