"""Pruebas unitarias e integración para el Agente de Administración de Precios (Tool-Use + HITL)."""

from __future__ import annotations

import io
from pathlib import Path
import sqlite3

from fastapi.testclient import TestClient
import pandas as pd
import pytest

from agente_precios.agente_administrador import AgenteAdministradorPrecios
from agente_precios.auditoria_precios import AuditoriaPrecios
from agente_precios.cliente_llm import (
    ClienteGemini,
    ClienteGroq,
    LlamadaHerramienta,
    RespuestaLLM,
    _herramientas_a_gemini,
    _mensajes_a_gemini,
    crear_cliente_llm,
    mensaje_asistente_api,
    mensaje_herramienta_api,
    separar_pensamiento_qwen,
)
from agente_precios.configuracion import ConfiguracionAgente
from agente_precios.herramientas_precios import (
    consultar_productos_por_filtro,
    crear_registro_herramientas,
    restaurar_precios_anteriores,
    simular_impacto_descuento,
)
from agente_precios.politica_precios import PoliticaPrecios
from agente_precios.puerta_humana import DecisionHumana, procesar_decision_humana
from agente_precios.punto_control import PuntoControlPrecios
from api.main import app
from api.routes import precios_agente as ruta_agente
from src.data import conexion
from src.data.inventario import importar_tablas, productos_en_base


PRODUCTOS_PRUEBA_CSV = (
    "sku,nombre,categoria,talla,color,precio,costo_unitario,stock\n"
    "J-32-N,Jean Slim Raw,pantalones,32,negro,200,100,4\n"
    "J-34-A,Jean Recto Azul,pantalones,34,azul,200,160,10\n"
    "P-M-B,Polera Básica,poleras,M,blanco,100,60,15\n"
    "C-L-N,Chaqueta Cuero,abrigos,L,negro,500,320,5\n"
)


class ClienteGuion:
    """Doble determinista del cliente Groq para pruebas offline reproducibles."""

    def __init__(self, respuestas: list[RespuestaLLM]) -> None:
        self._respuestas = list(respuestas)
        self.llamadas: list[dict] = []

    def completar(self, mensajes, sistema=None, herramientas=None, **_kwargs) -> RespuestaLLM:
        self.llamadas.append(
            {"mensajes": list(mensajes), "sistema": sistema, "herramientas": herramientas}
        )
        if not self._respuestas:
            return RespuestaLLM(texto="Operación finalizada.")
        return self._respuestas.pop(0)


@pytest.fixture
def entorno_agente(tmp_path: Path, monkeypatch):
    """Prepara una BD SQLite aislada, archivos temporales de HITL/auditoría y catálogo cargado."""
    monkeypatch.delenv("DATABASE_URL", raising=False)
    ruta_db = tmp_path / "tienda_agente.db"
    monkeypatch.setattr(conexion, "ruta_sqlite", lambda: ruta_db)

    df_prod = pd.read_csv(io.StringIO(PRODUCTOS_PRUEBA_CSV), dtype=str)
    importar_tablas([("productos", df_prod)])

    ruta_politica = tmp_path / "politica.json"
    ruta_politica.write_text(
        '{"descuento_automatico_maximo_porcentaje": 10.0, '
        '"cantidad_maxima_productos_automaticos": 2, '
        '"margen_minimo_permitido_porcentaje": 15.0, '
        '"monto_impacto_maximo_automatico": 200.0}',
        encoding="utf-8",
    )

    cfg = ConfiguracionAgente(
        llm_proveedor="auto",
        groq_api_key="clave-prueba",
        groq_model="qwen/qwen3.8-27b",
        groq_url="https://api.groq.com/openai/v1/chat/completions",
        gemini_api_key="",
        gemini_model="gemini-3.6-flash",
        gemini_base_url="https://generativelanguage.googleapis.com/v1beta/models",
        timeout_segundos=10.0,
        max_pasos=6,
        ruta_politica=ruta_politica,
        directorio_puntos_control=tmp_path / "puntos_control",
        ruta_auditoria=tmp_path / "auditoria.jsonl",
        ruta_trazas=tmp_path / "trazas.jsonl",
    )
    return cfg, ruta_db


def _precio_sku(sku: str) -> float:
    for p in productos_en_base():
        if p["sku"] == sku:
            return float(p["precio"])
    raise KeyError(sku)


def test_aislamiento_y_migracion_costo_unitario(tmp_path: Path, monkeypatch):
    """Verifica separación de pensamientos Qwen3 y migración de BD antigua sin costo_unitario."""
    texto, pensamientos = separar_pensamiento_qwen("<think>Analizando margen</think>Listo el análisis.")
    assert texto == "Listo el análisis."
    assert pensamientos == ["Analizando margen"]

    # Crear BD heredada sin columna costo_unitario
    ruta_antigua = tmp_path / "antigua.db"
    with sqlite3.connect(ruta_antigua) as conn:
        conn.execute(
            "CREATE TABLE productos (sku TEXT PRIMARY KEY, nombre TEXT, categoria TEXT, "
            "talla TEXT, color TEXT, precio REAL, stock INTEGER)"
        )
        conn.execute("INSERT INTO productos VALUES ('OLD-1', 'Camisa', 'camisas', 'M', 'blanco', 150, 5)")
        conn.commit()

    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(conexion, "ruta_sqlite", lambda: ruta_antigua)

    productos = consultar_productos_por_filtro(categoria="camisas")
    assert len(productos) == 1
    assert productos[0]["sku"] == "OLD-1"
    assert productos[0]["costo_unitario"] == 0.0


def test_flujo_autonomo_sin_hitl(entorno_agente):
    """Criterio 2: Descuento 5% en 1 producto saludable actualiza BD sin crear punto de control."""
    cfg, _ = entorno_agente
    cliente = ClienteGuion(
        [
            RespuestaLLM(
                texto="",
                llamadas=[
                    LlamadaHerramienta(
                        id="call_1",
                        nombre="consultar_productos_por_filtro",
                        entrada={"categoria": "pantalones", "stock_minimo": None, "nombre_parcial": "Raw"},
                    )
                ],
            ),
            RespuestaLLM(
                texto="",
                llamadas=[
                    LlamadaHerramienta(
                        id="call_2",
                        nombre="simular_impacto_descuento",
                        entrada={"skus_productos": ["J-32-N"], "porcentaje_descuento": 5.0},
                    )
                ],
            ),
            RespuestaLLM(
                texto="",
                llamadas=[
                    LlamadaHerramienta(
                        id="call_3",
                        nombre="aplicar_cambio_precios",
                        entrada={
                            "lista_modificaciones": [{"sku": "J-32-N", "precio_nuevo": 190.0}],
                            "motivo": "Promoción puntual de vitrina",
                        },
                    )
                ],
            ),
            RespuestaLLM(texto="Se aplicó el 5% de descuento al SKU J-32-N. Nuevo precio: Bs 190.00."),
        ]
    )

    agente = AgenteAdministradorPrecios(configuracion=cfg, cliente=cliente)
    res = agente.consultar("Baja un 5% el precio de J-32-N", sesion_id="admin-test")

    assert res["estado"] == "COMPLETADO"
    assert res["solicitud_aprobacion"] is None
    assert res["traza_herramientas"] == [
        "consultar_productos_por_filtro",
        "simular_impacto_descuento",
        "aplicar_cambio_precios",
    ]
    assert _precio_sku("J-32-N") == pytest.approx(190.0)
    assert agente.punto_control.listar_pendientes() == []

    historial = agente.auditoria.leer()
    assert len(historial) == 1
    assert historial[0]["decision"] == "EJECUCION_AUTOMATICA"


def test_intercepcion_hitl_por_politica_y_rechazo(entorno_agente):
    """Criterio 3 y 4 (Rechazo): Descuento 30% y >=3 productos bloquea escritura, pausa y rechaza."""
    cfg, _ = entorno_agente
    cliente = ClienteGuion(
        [
            RespuestaLLM(
                texto="",
                llamadas=[
                    LlamadaHerramienta(
                        id="call_apply",
                        nombre="aplicar_cambio_precios",
                        entrada={
                            "lista_modificaciones": [
                                {"sku": "J-32-N", "precio_nuevo": 140.0},
                                {"sku": "J-34-A", "precio_nuevo": 140.0},
                                {"sku": "P-M-B", "precio_nuevo": 70.0},
                            ],
                            "motivo": "Liquidación masiva 30%",
                        },
                    )
                ],
            ),
            RespuestaLLM(texto="Entendido, operación cancelada por el supervisor."),
        ]
    )

    agente = AgenteAdministradorPrecios(configuracion=cfg, cliente=cliente)
    res = agente.consultar("Aplica 30% de descuento a 3 prendas", sesion_id="admin-1")

    assert res["estado"] == "PENDIENTE_APROBACION"
    sol = res["solicitud_aprobacion"]
    assert sol is not None
    assert len(sol["motivos_alerta"]) >= 3  # descuento > 10%, > 2 productos, margen < 15%, impacto > 200
    assert _precio_sku("J-32-N") == pytest.approx(200.0)  # BD intacta antes de aprobar
    assert _precio_sku("J-34-A") == pytest.approx(200.0)

    pendientes = agente.punto_control.listar_pendientes()
    assert len(pendientes) == 1
    id_sol = pendientes[0]["id_solicitud"]

    res_rechazo = procesar_decision_humana(
        id_solicitud=id_sol,
        decision="RECHAZAR",
        supervisor="Ramiro",
        comentario="Margen demasiado bajo",
        agente=agente,
    )
    assert res_rechazo["estado"] == "RECHAZADO"
    assert _precio_sku("J-32-N") == pytest.approx(200.0)
    assert agente.punto_control.listar_pendientes() == []
    assert agente.punto_control.cargar(id_sol)["estado"] == "RECHAZADO"

    # Politica recuerda el rechazo en la misma sesión
    nivel, motivos, _ = agente.politica.evaluar_llamada(
        "aplicar_cambio_precios",
        {"lista_modificaciones": [{"sku": "J-32-N", "precio_nuevo": 195.0}], "motivo": "Reintento"},
    )
    assert nivel.name == "APROBAR"
    assert any("rechazado" in m.lower() for m in motivos)


def test_aprobacion_modificacion_y_reversion(entorno_agente):
    """Criterio 4 (Aprobar y Modificar): Ajusta %, actualiza BD, audita y permite revertir."""
    cfg, _ = entorno_agente
    cliente = ClienteGuion(
        [
            RespuestaLLM(
                texto="",
                llamadas=[
                    LlamadaHerramienta(
                        id="call_big",
                        nombre="aplicar_cambio_precios",
                        entrada={
                            "lista_modificaciones": [
                                {"sku": "J-32-N", "precio_nuevo": 150.0},
                                {"sku": "C-L-N", "precio_nuevo": 350.0},
                            ],
                            "motivo": "Campaña VIP",
                        },
                    )
                ],
            ),
            RespuestaLLM(texto="Cambios ajustados al 15% y aplicados correctamente."),
        ]
    )

    agente = AgenteAdministradorPrecios(configuracion=cfg, cliente=cliente)
    res = agente.consultar("Aplica descuento fuerte a J-32-N y C-L-N")
    assert res["estado"] == "PENDIENTE_APROBACION"
    id_sol = res["solicitud_aprobacion"]["id_solicitud"]

    res_mod = agente.reanudar(
        id_solicitud=id_sol,
        decision=DecisionHumana(
            decision="MODIFICAR_Y_APROBAR",
            supervisor="Ramiro",
            comentario="Reducir descuento a 15%",
            porcentaje_ajustado=15.0,
        ),
    )
    assert res_mod["estado"] == "APROBADO"
    assert _precio_sku("J-32-N") == pytest.approx(170.0)  # 200 * 0.85
    assert _precio_sku("C-L-N") == pytest.approx(425.0)  # 500 * 0.85
    assert agente.punto_control.cargar(id_sol)["estado"] == "APROBADO"

    # Revertir precios usando la herramienta restaurar_precios_anteriores
    aud_id = res_mod["auditoria_id"]
    rev = restaurar_precios_anteriores(id_auditoria=aud_id, auditoria=agente.auditoria)
    assert rev["total_actualizados"] == 2
    assert _precio_sku("J-32-N") == pytest.approx(200.0)
    assert _precio_sku("C-L-N") == pytest.approx(500.0)


def test_endpoints_api_agente_precios(entorno_agente, monkeypatch):
    """Prueba de integración HTTP sobre /api/agente-precios/* con TestClient."""
    cfg, _ = entorno_agente
    cliente_guion = ClienteGuion(
        [
            RespuestaLLM(
                texto="",
                llamadas=[
                    LlamadaHerramienta(
                        id="call_http",
                        nombre="aplicar_cambio_precios",
                        entrada={
                            "lista_modificaciones": [{"sku": "C-L-N", "precio_nuevo": 350.0}],
                            "motivo": "Liquidación chaqueta",
                        },
                    )
                ],
            ),
            RespuestaLLM(texto="Aprobación procesada vía API."),
        ]
    )
    agente = AgenteAdministradorPrecios(configuracion=cfg, cliente=cliente_guion)

    monkeypatch.setattr(ruta_agente, "cargar_configuracion", lambda requerir_api_key=False: cfg)
    monkeypatch.setattr(ruta_agente, "_crear_agente", lambda: agente)

    client = TestClient(app)

    # 1. Consultar provoca pausa HITL
    r1 = client.post(
        "/api/agente-precios/consultar",
        json={"mensaje": "Baja la chaqueta de cuero a 350 Bs", "sesion_id": "web-1"},
    )
    assert r1.status_code == 200
    d1 = r1.json()
    assert d1["estado"] == "PENDIENTE_APROBACION"
    id_sol = d1["solicitud_aprobacion"]["id_solicitud"]

    # 2. Listar pendientes muestra la solicitud
    r2 = client.get("/api/agente-precios/pendientes")
    assert r2.status_code == 200
    assert r2.json()["total"] == 1

    # 3. Resolver aprobando actualiza BD y auditoría
    r3 = client.post(
        "/api/agente-precios/resolver",
        json={
            "id_solicitud": id_sol,
            "decision": "APROBAR",
            "supervisor": "Supervisor API",
            "comentario": "Autorizado",
        },
    )
    assert r3.status_code == 200
    d3 = r3.json()
    assert d3["estado"] == "APROBADO"
    assert d3["auditoria_id"].startswith("aud-")
    assert _precio_sku("C-L-N") == pytest.approx(350.0)

    # 4. Consultar auditoría
    r4 = client.get("/api/agente-precios/auditoria")
    assert r4.status_code == 200
    assert r4.json()["total"] >= 2

    # 5. Reintentar resolver la misma solicitud devuelve 400
    r5 = client.post(
        "/api/agente-precios/resolver",
        json={"id_solicitud": id_sol, "decision": "APROBAR", "supervisor": "Supervisor API"},
    )
    assert r5.status_code == 400


def test_seleccion_proveedor_groq_y_gemini(entorno_agente):
    """Verifica selección automática y manual entre Groq y Gemini."""
    cfg_groq, _ = entorno_agente
    assert cfg_groq.proveedor_activo() == "groq"
    assert isinstance(crear_cliente_llm(cfg_groq), ClienteGroq)

    cfg_gemini = ConfiguracionAgente(
        llm_proveedor="auto",
        groq_api_key="",
        groq_model="qwen/qwen3.8-27b",
        groq_url=cfg_groq.groq_url,
        gemini_api_key="AIza-clave-prueba",
        gemini_model="gemini-3.6-flash",
        gemini_base_url=cfg_groq.gemini_base_url,
        timeout_segundos=10.0,
        max_pasos=6,
        ruta_politica=cfg_groq.ruta_politica,
        directorio_puntos_control=cfg_groq.directorio_puntos_control,
        ruta_auditoria=cfg_groq.ruta_auditoria,
    )
    assert cfg_gemini.proveedor_activo() == "gemini"
    assert isinstance(crear_cliente_llm(cfg_gemini), ClienteGemini)

    cfg_forzado_groq = ConfiguracionAgente(
        llm_proveedor="groq",
        groq_api_key="gsk-prueba",
        groq_model="qwen/qwen3.8-27b",
        groq_url=cfg_groq.groq_url,
        gemini_api_key="AIza-clave-prueba",
        gemini_model="gemini-3.6-flash",
        gemini_base_url=cfg_groq.gemini_base_url,
        timeout_segundos=10.0,
        max_pasos=6,
        ruta_politica=cfg_groq.ruta_politica,
        directorio_puntos_control=cfg_groq.directorio_puntos_control,
        ruta_auditoria=cfg_groq.ruta_auditoria,
    )
    assert cfg_forzado_groq.proveedor_activo() == "groq"


def test_gemini_esquema_herramientas_y_llamada_http(entorno_agente, monkeypatch):
    """Verifica conversión de tools a Gemini, thoughtSignature y petición urllib."""
    import json
    import urllib.request

    cfg_base, _ = entorno_agente
    cfg_gemini = ConfiguracionAgente(
        llm_proveedor="gemini",
        groq_api_key="",
        groq_model="qwen/qwen3.8-27b",
        groq_url=cfg_base.groq_url,
        gemini_api_key="AIza-test-key",
        gemini_model="gemini-3.6-flash",
        gemini_base_url="https://generativelanguage.googleapis.com/v1beta/models",
        timeout_segundos=10.0,
        max_pasos=6,
        ruta_politica=cfg_base.ruta_politica,
        directorio_puntos_control=cfg_base.directorio_puntos_control,
        ruta_auditoria=cfg_base.ruta_auditoria,
    )

    registro = crear_registro_herramientas(AuditoriaPrecios(cfg_gemini.ruta_auditoria))
    tools_gemini = _herramientas_a_gemini(registro.a_api())
    decls = tools_gemini[0]["functionDeclarations"]
    assert len(decls) == 5
    assert decls[0]["name"] == "clasificar_intencion_tienda"
    consulta_params = decls[1]["parameters"]
    assert "additionalProperties" not in consulta_params
    assert consulta_params["properties"]["categoria"]["type"] == "string"
    assert consulta_params["properties"]["categoria"]["nullable"] is True

    peticiones_capturadas = []

    class _RespuestaFalsa:
        def __init__(self, payload: dict):
            self._bytes = json.dumps(payload).encode("utf-8")

        def read(self) -> bytes:
            return self._bytes

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    def _fake_urlopen(req, timeout=None):
        peticiones_capturadas.append(
            {
                "url": req.full_url,
                "headers": dict(req.header_items()),
                "body": json.loads(req.data.decode("utf-8")),
                "timeout": timeout,
            }
        )
        return _RespuestaFalsa(
            {
                "modelVersion": "gemini-3.6-flash",
                "usageMetadata": {"promptTokenCount": 42, "candidatesTokenCount": 18},
                "candidates": [
                    {
                        "finishReason": "STOP",
                        "content": {
                            "parts": [
                                {"thought": True, "text": "Debo buscar pantalones primero."},
                                {
                                    "functionCall": {
                                        "name": "consultar_productos_por_filtro",
                                        "args": {"categoria": "pantalones"},
                                    },
                                    "thoughtSignature": "sig-xyz-123",
                                },
                            ]
                        },
                    }
                ],
            }
        )

    monkeypatch.setattr(urllib.request, "urlopen", _fake_urlopen)

    cliente = ClienteGemini(cfg_gemini)
    resp = cliente.completar(
        mensajes=[{"role": "user", "content": "Lista pantalones"}],
        sistema="Eres administrador",
        herramientas=registro.a_api(),
    )

    assert len(peticiones_capturadas) == 1
    cap = peticiones_capturadas[0]
    assert cap["url"].endswith("/gemini-3.6-flash:generateContent")
    assert cap["headers"]["X-goog-api-key"] == "AIza-test-key"
    assert resp.pensamientos == ["Debo buscar pantalones primero."]
    assert len(resp.llamadas) == 1
    assert resp.llamadas[0].nombre == "consultar_productos_por_filtro"
    assert resp.llamadas[0].metadatos["thought_signature"] == "sig-xyz-123"

    # Verificar que thoughtSignature y functionResponse sobreviven en el historial para el turno 2
    historial = [
        {"role": "user", "content": "Lista pantalones"},
        mensaje_asistente_api(resp),
        mensaje_herramienta_api(resp.llamadas[0].id, '[{"sku": "J-32-N"}]'),
    ]
    contents_t2 = _mensajes_a_gemini(historial)
    assert contents_t2[1]["role"] == "model"
    assert contents_t2[1]["parts"][0]["thoughtSignature"] == "sig-xyz-123"
    assert contents_t2[2]["role"] == "user"
    assert contents_t2[2]["parts"][0]["functionResponse"]["name"] == "consultar_productos_por_filtro"


def test_herramienta_clasificador_primer_parcial_y_fallo_prediccion(entorno_agente, monkeypatch):
    """Verifica uso del clasificador del 1.er parcial como tool y manejo claro de fallos."""
    import src.models.predict as modulo_predict

    cfg, _ = entorno_agente

    # 1. Caso exitoso: usa predecir() del primer parcial + inventario
    monkeypatch.setattr(
        modulo_predict,
        "predecir",
        lambda texto: {
            "texto": texto,
            "intencion": "consultar_precio",
            "intencion_detectada": "consultar_precio",
            "probabilidad": 0.9125,
            "umbral": 0.35,
            "confianza_suficiente": True,
            "top3": [{"intencion": "consultar_precio", "probabilidad": 0.9125}],
        },
    )

    cliente_ok = ClienteGuion(
        [
            RespuestaLLM(
                texto="",
                llamadas=[
                    LlamadaHerramienta(
                        id="c_clf",
                        nombre="clasificar_intencion_tienda",
                        entrada={"texto": "¿Cuánto cuesta el Jean Slim Raw?"},
                    )
                ],
            ),
            RespuestaLLM(
                texto="",
                llamadas=[
                    LlamadaHerramienta(
                        id="c_inv",
                        nombre="consultar_productos_por_filtro",
                        entrada={"categoria": "pantalones", "stock_minimo": None, "nombre_parcial": "Slim"},
                    )
                ],
            ),
            RespuestaLLM(texto="El Jean Slim Raw cuesta Bs 200.00 (clasificado como consultar_precio)."),
        ]
    )

    agente = AgenteAdministradorPrecios(configuracion=cfg, cliente=cliente_ok)
    res_ok = agente.consultar("¿Cuánto cuesta el Jean Slim Raw?", sesion_id="test-clf")
    assert res_ok["estado"] == "COMPLETADO"
    assert res_ok["ruta_seleccionada"] == "consulta_inventario_y_clasificacion"
    assert res_ok["traza_herramientas"] == [
        "clasificar_intencion_tienda",
        "consultar_productos_por_filtro",
    ]
    assert any(
        ev["tipo"] == "observacion"
        and ev["detalle"]["herramienta"] == "clasificar_intencion_tienda"
        and not ev["detalle"]["es_error"]
        for ev in res_ok["registro_ejecucion"]
    )
    assert cfg.ruta_trazas.is_file()

    # 2. Caso de fallo del servicio de predicción (escenario 5 de la rúbrica)
    def _fallar_predict(_texto: str):
        raise FileNotFoundError("modelo.joblib no disponible")

    monkeypatch.setattr(modulo_predict, "predecir", _fallar_predict)
    cliente_err = ClienteGuion(
        [
            RespuestaLLM(
                texto="",
                llamadas=[
                    LlamadaHerramienta(
                        id="c_fail",
                        nombre="clasificar_intencion_tienda",
                        entrada={"texto": "¿Tienen pantalones?"},
                    )
                ],
            ),
            RespuestaLLM(
                texto="El servicio de clasificación no está disponible en este momento; intenta más tarde."
            ),
        ]
    )
    agente_err = AgenteAdministradorPrecios(configuracion=cfg, cliente=cliente_err)
    res_err = agente_err.consultar("¿Tienen pantalones?", sesion_id="test-fallo")
    assert res_err["estado"] == "COMPLETADO"
    assert res_err["ruta_seleccionada"] == "error_servicio_prediccion"
    obs_err = [
        ev["detalle"]
        for ev in res_err["registro_ejecucion"]
        if ev["tipo"] == "observacion" and ev["detalle"]["herramienta"] == "clasificar_intencion_tienda"
    ]
    assert len(obs_err) == 1 and obs_err[0]["es_error"] is True


