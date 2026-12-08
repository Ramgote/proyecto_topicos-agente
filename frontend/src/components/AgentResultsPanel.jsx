import React from 'react'
import TarjetaAprobacionPrecio from './TarjetaAprobacionPrecio.jsx'

/**
 * Vista lateral derecha exclusiva para el modo `admin_precios`.
 * Muestra trazabilidad del agente, salida del clasificador del 1.er parcial,
 * tablas estructuradas de productos/simulaciones/cambios y la tarjeta HITL.
 */
export default function AgentResultsPanel({
  agentResult = null,
  onToggle,
  onResolveApproval
}) {
  const estado = agentResult?.estado || 'ESPERA'
  const ruta = agentResult?.ruta_seleccionada || ''
  const herramientas = agentResult?.traza_herramientas || []
  const datos = agentResult?.datos_estructurados || {}
  const clasificacion = datos.clasificacion || null
  const productos = datos.productos_consultados || []
  const simulacion = datos.simulacion || null
  const cambiosAplicados = datos.cambios_aplicados || null
  const errorServicio = datos.error_servicio || null
  const solicitud = agentResult?.solicitud_aprobacion || null
  const resolucion = agentResult?.resolucion || null
  const registro = agentResult?.registro_ejecucion || []

  const estadoFinal = resolucion?.estado || estado

  function badgeClassForStatus(st) {
    if (st === 'PENDIENTE_APROBACION') return 'is-pending'
    if (st === 'RECHAZADO') return 'is-rejected'
    if (st === 'APROBADO' || st === 'COMPLETADO') return 'is-ok'
    return 'is-idle'
  }

  return (
    <div className="drawer-inner agent-drawer-inner">
      <div className="panel-header">
        <div className="header-left">
          <button type="button" className="back-btn" onClick={onToggle} title="Cerrar panel">
            ‹
          </button>
          <div>
            <span className="panel-tag">RIGHT SECTION · AGENTE</span>
            <h3 className="panel-title">Resultados y Trazabilidad</h3>
          </div>
        </div>
        <span className={`agent-status-pill ${badgeClassForStatus(estadoFinal)}`}>
          {estadoFinal === 'ESPERA' ? 'Listo' : estadoFinal}
        </span>
      </div>

      {!agentResult ? (
        <div className="agent-empty-state">
          <div className="agent-empty-title">Panel de Control del Agente de Precios</div>
          <p className="agent-empty-desc">
            Envía una consulta o instrucción en el chat central para visualizar aquí la clasificación del
            modelo base, tablas comparativas de inventario, simulaciones de margen y las aprobaciones HITL.
          </p>
          <div className="agent-policy-box">
            <div className="agent-policy-title">Umbrales autónomos (politica_comercial.json)</div>
            <div className="agent-policy-grid">
              <span>Descuento máx.: <strong>10%</strong></span>
              <span>Productos máx.: <strong>2 SKUs</strong></span>
              <span>Margen mínimo: <strong>15%</strong></span>
              <span>Impacto máx.: <strong>Bs 200</strong></span>
            </div>
          </div>
        </div>
      ) : (
        <div className="steps-flow agent-steps-flow">
          {/* 1. Consulta y Ruta seleccionada */}
          <div className="step-card">
            <div className="step-number-title">
              <span className="step-badge">1</span>
              <div className="title-with-pill">
                <h4>Ejecución y Ruta</h4>
                {ruta && <span className="agent-route-pill">{ruta}</span>}
              </div>
            </div>
            <div className="step-box original-box">
              <p className="step-content original-text">"{agentResult.consulta}"</p>
              {herramientas.length > 0 && (
                <div className="agent-tools-flow">
                  {herramientas.map((tool, idx) => (
                    <span key={`${tool}-${idx}`} className="agent-tool-chip">
                      {idx + 1}. {tool}
                    </span>
                  ))}
                </div>
              )}
            </div>
          </div>

          {/* Alerta si hubo error técnico en alguna herramienta */}
          {errorServicio && (
            <div className="agent-error-banner">
              <strong>Error controlado en {errorServicio.herramienta}:</strong>{' '}
              <span>{errorServicio.mensaje}</span>
            </div>
          )}

          {/* 2. Salida real del Modelo del 1.er Parcial */}
          {clasificacion && (
            <div className="step-card">
              <div className="step-number-title">
                <span className="step-badge">2</span>
                <div className="title-with-pill">
                  <h4>Modelo 1.er Parcial (OOD + Intención)</h4>
                  <span className="confidence-pill">
                    {(Number(clasificacion.probabilidad || 0) * 100).toFixed(1)}%
                  </span>
                </div>
              </div>
              <div className="step-box model-box agent-ml-box">
                <div className="agent-ml-row">
                  <span>
                    Intención: <strong>{clasificacion.intencion}</strong>
                    {clasificacion.intencion === 'no_entendido' && clasificacion.intencion_detectada && (
                      <span className="agent-ml-sub"> (candidata: {clasificacion.intencion_detectada})</span>
                    )}
                  </span>
                  <span className="agent-ml-sub">
                    Umbral: {(Number(clasificacion.umbral || 0) * 100).toFixed(1)}%
                  </span>
                </div>
                {Array.isArray(clasificacion.top3) && clasificacion.top3.length > 0 && (
                  <div className="agent-top3-chips">
                    {clasificacion.top3.map((t) => (
                      <span key={t.intencion} className="agent-mini-chip">
                        {t.intencion}: {(Number(t.probabilidad || 0) * 100).toFixed(1)}%
                      </span>
                    ))}
                  </div>
                )}
              </div>
            </div>
          )}

          {/* 3. Tarjeta de Supervisión Humana HITL (cuando requiere aprobación) */}
          {solicitud && (
            <div className="step-card">
              <div className="step-number-title">
                <span className="step-badge">3</span>
                <h4>Revisión Humana Obligatoria (HITL)</h4>
              </div>
              <TarjetaAprobacionPrecio
                solicitud={solicitud}
                resolucion={resolucion}
                onResolver={onResolveApproval}
              />
            </div>
          )}

          {/* 4a. Tabla de cambios aplicados directamente en BD */}
          {cambiosAplicados && Array.isArray(cambiosAplicados.productos_afectados) && cambiosAplicados.productos_afectados.length > 0 && (
            <div className="step-card">
              <div className="step-number-title">
                <span className="step-badge">★</span>
                <h4>Precios Actualizados en Base de Datos</h4>
              </div>
              <div className="agent-table-card">
                {cambiosAplicados.motivo && (
                  <div className="agent-table-meta">Motivo: {cambiosAplicados.motivo}</div>
                )}
                <div className="hitl-table-wrap">
                  <table className="hitl-table agent-data-table">
                    <thead>
                      <tr>
                        <th>Producto / SKU</th>
                        <th>Anterior</th>
                        <th>Nuevo</th>
                        <th>Stock</th>
                      </tr>
                    </thead>
                    <tbody>
                      {cambiosAplicados.productos_afectados.map((item, idx) => (
                        <tr key={item.sku || idx}>
                          <td>
                            <div className="hitl-prod-name">{item.nombre}</div>
                            <div className="hitl-prod-sku">{item.sku}</div>
                          </td>
                          <td>Bs {Number(item.precio_anterior).toFixed(2)}</td>
                          <td className="hitl-price-new">Bs {Number(item.precio_nuevo).toFixed(2)}</td>
                          <td>{item.stock_actual}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            </div>
          )}

          {/* 4b. Tabla de Simulación (si no está ya mostrada dentro de HITL) */}
          {!solicitud && simulacion && Array.isArray(simulacion.productos) && simulacion.productos.length > 0 && (
            <div className="step-card">
              <div className="step-number-title">
                <span className="step-badge">S</span>
                <div className="title-with-pill">
                  <h4>Simulación de Descuento ({simulacion.porcentaje_descuento}%)</h4>
                  <span className="hitl-impact">
                    Impacto: <strong>Bs {Number(simulacion.impacto_financiero_total || 0).toFixed(2)}</strong>
                  </span>
                </div>
              </div>
              <div className="agent-table-card">
                <div className="hitl-table-wrap">
                  <table className="hitl-table agent-data-table">
                    <thead>
                      <tr>
                        <th>Producto / SKU</th>
                        <th>Actual</th>
                        <th>Nuevo</th>
                        <th>Margen %</th>
                      </tr>
                    </thead>
                    <tbody>
                      {simulacion.productos.map((item, idx) => (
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
              </div>
            </div>
          )}

          {/* 4c. Tabla de Catálogo Consultado (si no hay tarjeta HITL ni simulación activa) */}
          {!solicitud && !cambiosAplicados && productos.length > 0 && (
            <div className="step-card">
              <div className="step-number-title">
                <span className="step-badge">T</span>
                <div className="title-with-pill">
                  <h4>Productos Consultados ({productos.length})</h4>
                </div>
              </div>
              <div className="agent-table-card">
                <div className="hitl-table-wrap">
                  <table className="hitl-table agent-data-table">
                    <thead>
                      <tr>
                        <th>Producto / SKU</th>
                        <th>Precio</th>
                        <th>Costo</th>
                        <th>Margen</th>
                        <th>Stock</th>
                      </tr>
                    </thead>
                    <tbody>
                      {productos.map((p, idx) => {
                        const margen = Number(p.margen_actual_porcentaje || 0)
                        return (
                          <tr key={p.sku || idx}>
                            <td>
                              <div className="hitl-prod-name">
                                {p.nombre}{p.talla ? ` (${p.talla})` : ''}
                              </div>
                              <div className="hitl-prod-sku">{p.sku} · {p.categoria}</div>
                            </td>
                            <td className="hitl-price-new">Bs {Number(p.precio_actual).toFixed(2)}</td>
                            <td>Bs {Number(p.costo_unitario).toFixed(2)}</td>
                            <td>
                              <span className={`hitl-margin-tag ${margen < 15 ? 'is-low' : 'is-ok'}`}>
                                {margen.toFixed(1)}%
                              </span>
                            </td>
                            <td>{p.stock_actual}</td>
                          </tr>
                        )
                      })}
                    </tbody>
                  </table>
                </div>
              </div>
            </div>
          )}

          {/* 5. Registro auditable compacto */}
          {registro.length > 0 && (
            <details className="agent-trace-details">
              <summary className="agent-trace-summary">
                Ver registro técnico de ejecución ({registro.length} eventos)
              </summary>
              <div className="agent-trace-list">
                {registro.map((ev, idx) => (
                  <div key={idx} className="agent-trace-item">
                    <span className="agent-trace-type">{ev.tipo}</span>
                    <span className="agent-trace-detail">
                      {typeof ev.detalle === 'string'
                        ? ev.detalle
                        : ev.detalle?.herramienta
                          ? `${ev.detalle.herramienta}${ev.detalle.nivel ? ` [${ev.detalle.nivel}]` : ''}${ev.detalle.es_error ? ' (ERROR)' : ''}`
                          : JSON.stringify(ev.detalle)}
                    </span>
                  </div>
                ))}
              </div>
            </details>
          )}
        </div>
      )}
    </div>
  )
}
