import React, { useState } from 'react'

/**
 * Tarjeta de supervisión humana (HITL) renderizada dentro del chat cuando
 * el Agente de Precios intercepta una operación de alto impacto financiero.
 */
export default function TarjetaAprobacionPrecio({
  solicitud,
  resolucion = null,
  onResolver
}) {
  const [porcentajeAjustado, setPorcentajeAjustado] = useState('')
  const [comentario, setComentario] = useState('')
  const [enviando, setEnviando] = useState(false)
  const [errorLocal, setErrorLocal] = useState('')

  if (!solicitud) return null

  const motivos = solicitud.motivos_alerta || []
  const cambios = solicitud.resumen_cambios || []
  const impactoTotal = Number(solicitud.impacto_financiero_total || 0).toFixed(2)
  const yaResuelta = Boolean(resolucion)

  async function ejecutarDecision(decision) {
    if (enviando || yaResuelta) return
    setErrorLocal('')

    let porcentajeNum = null
    if (decision === 'MODIFICAR_Y_APROBAR') {
      const parsed = parseFloat(porcentajeAjustado)
      if (Number.isNaN(parsed) || parsed <= 0 || parsed >= 100) {
        setErrorLocal('Ingresa un porcentaje válido entre 0.1 y 99.9.')
        return
      }
      porcentajeNum = parsed
    }

    setEnviando(true)
    try {
      await onResolver({
        id_solicitud: solicitud.id_solicitud,
        decision,
        supervisor: 'Administrador Web',
        comentario: comentario.trim(),
        porcentaje_ajustado: porcentajeNum
      })
    } finally {
      setEnviando(false)
    }
  }

  return (
    <div className={`hitl-card ${yaResuelta ? 'is-resolved' : ''}`}>
      <div className="hitl-card-header">
        <div className="hitl-title-group">
          <span className="hitl-badge-warn">Supervisión Humana Requerida (HITL)</span>
          <span className="hitl-req-id">ID: {solicitud.id_solicitud}</span>
        </div>
        <span className="hitl-impact">
          Impacto en stock: <strong>Bs {impactoTotal}</strong>
        </span>
      </div>

      {motivos.length > 0 && (
        <div className="hitl-alerts">
          {motivos.map((motivo, idx) => (
            <span key={idx} className="hitl-alert-pill">
              ⚠ {motivo}
            </span>
          ))}
        </div>
      )}

      {cambios.length > 0 && (
        <div className="hitl-table-wrap">
          <table className="hitl-table">
            <thead>
              <tr>
                <th>Producto / SKU</th>
                <th>Actual</th>
                <th>Propuesto</th>
                <th>Margen %</th>
              </tr>
            </thead>
            <tbody>
              {cambios.map((item, idx) => (
                <tr key={item.sku || idx}>
                  <td>
                    <div className="hitl-prod-name">{item.nombre}</div>
                    <div className="hitl-prod-sku">{item.sku}</div>
                  </td>
                  <td>Bs {Number(item.precio_actual).toFixed(2)}</td>
                  <td className="hitl-price-new">Bs {Number(item.precio_nuevo).toFixed(2)}</td>
                  <td>
                    <span className={`hitl-margin-tag ${item.alerta_margen ? 'is-low' : 'is-ok'}`}>
                      {Number(item.margen_nuevo).toFixed(1)}%
                    </span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {yaResuelta ? (
        <div className={`hitl-resolved-banner ${resolucion.estado === 'APROBADO' ? 'is-approved' : 'is-rejected'}`}>
          <strong>{resolucion.estado}</strong>
          {resolucion.auditoria_id && <span> · Auditoría: {resolucion.auditoria_id}</span>}
        </div>
      ) : (
        <div className="hitl-controls">
          <div className="hitl-inputs-row">
            <input
              type="number"
              min="0.1"
              max="99.9"
              step="0.5"
              className="hitl-input-pct"
              placeholder="Nuevo % (ej. 15)"
              value={porcentajeAjustado}
              onChange={(e) => setPorcentajeAjustado(e.target.value)}
              disabled={enviando}
            />
            <input
              type="text"
              className="hitl-input-comment"
              placeholder="Comentario opcional del supervisor..."
              value={comentario}
              onChange={(e) => setComentario(e.target.value)}
              disabled={enviando}
            />
          </div>

          {errorLocal && <div className="hitl-error-msg">{errorLocal}</div>}

          <div className="hitl-actions-row">
            <button
              type="button"
              className="hitl-btn approve"
              disabled={enviando}
              onClick={() => ejecutarDecision('APROBAR')}
            >
              {enviando ? 'Procesando...' : 'Aprobar Cambio'}
            </button>
            <button
              type="button"
              className="hitl-btn adjust"
              disabled={enviando || !porcentajeAjustado}
              onClick={() => ejecutarDecision('MODIFICAR_Y_APROBAR')}
            >
              Aplicar con Nuevo %
            </button>
            <button
              type="button"
              className="hitl-btn reject"
              disabled={enviando}
              onClick={() => ejecutarDecision('RECHAZAR')}
            >
              Rechazar
            </button>
          </div>
        </div>
      )}
    </div>
  )
}
