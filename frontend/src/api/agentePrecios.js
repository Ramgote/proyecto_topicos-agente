const API_BASE_URL = import.meta.env.VITE_API_URL || 'http://localhost:8000'

/**
 * Envía una instrucción en lenguaje natural al Agente Administrador de Precios.
 */
export async function consultarAgentePrecios(mensaje, sesionId = 'admin-web') {
  try {
    const response = await fetch(`${API_BASE_URL}/api/agente-precios/consultar`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ mensaje, sesion_id: sesionId })
    })
    const data = await response.json().catch(() => ({}))
    if (!response.ok) {
      return {
        ok: false,
        error: data.detalle || data.error || `Error HTTP ${response.status}`
      }
    }
    return { ok: true, data }
  } catch (err) {
    return {
      ok: false,
      error: 'No se pudo conectar con la API del Agente de Precios (revisa que FastAPI esté activo).'
    }
  }
}

/**
 * Resuelve una solicitud pausada en Puerta Humana (APROBAR, MODIFICAR_Y_APROBAR o RECHAZAR).
 */
export async function resolverSolicitudPrecio({
  id_solicitud,
  decision,
  supervisor = 'Administrador',
  comentario = '',
  porcentaje_ajustado = null
}) {
  try {
    const response = await fetch(`${API_BASE_URL}/api/agente-precios/resolver`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        id_solicitud,
        decision,
        supervisor,
        comentario,
        porcentaje_ajustado
      })
    })
    const data = await response.json().catch(() => ({}))
    if (!response.ok) {
      return {
        ok: false,
        error: data.detalle || data.error || `Error HTTP ${response.status}`
      }
    }
    return { ok: true, data }
  } catch (err) {
    return {
      ok: false,
      error: 'Error de conexión al intentar resolver la solicitud.'
    }
  }
}

/**
 * Lista solicitudes pausadas pendientes de aprobación.
 */
export async function obtenerPendientesPrecios() {
  try {
    const response = await fetch(`${API_BASE_URL}/api/agente-precios/pendientes`)
    if (!response.ok) return { total: 0, pendientes: [] }
    return await response.json()
  } catch {
    return { total: 0, pendientes: [] }
  }
}

/**
 * Consulta la bitácora de auditoría del agente.
 */
export async function obtenerAuditoriaPrecios(limite = 20) {
  try {
    const response = await fetch(`${API_BASE_URL}/api/agente-precios/auditoria?limite=${limite}`)
    if (!response.ok) return { total: 0, registros: [] }
    return await response.json()
  } catch {
    return { total: 0, registros: [] }
  }
}
