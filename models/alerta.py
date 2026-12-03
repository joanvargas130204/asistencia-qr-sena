"""
Modelo de Alertas de deserción (RN-07).

  * Riesgo ALTO     : 3 o más inasistencias consecutivas (umbral_alerta_alta).
  * Riesgo MODERADO : inasistencia superior al 10 % de las sesiones (umbral_alerta_moderada).

evaluar_ficha() se ejecuta al cerrar cada sesión: crea o actualiza UNA alerta activa por
aprendiz y ficha, y resuelve automáticamente las que ya no aplican.
"""
from models.db import ejecutar_consulta


def _umbral(clave, defecto):
    fila = ejecutar_consulta("SELECT valor FROM configuracion WHERE clave = %s", (clave,), fetchone=True)
    try:
        return int(fila['valor']) if fila else defecto
    except (TypeError, ValueError):
        return defecto


def obtener_por_instructor(instructor_id):
    query = """
        SELECT a.*, u.nombre as aprendiz_nombre, u.documento as aprendiz_documento, f.numero as ficha_numero
        FROM alertas a
        JOIN usuarios u ON a.aprendiz_id = u.id
        JOIN fichas f ON a.ficha_id = f.id
        WHERE f.instructor_id = %s
        ORDER BY (a.estado = 'activa') DESC, a.porcentaje_riesgo DESC, a.created_at DESC
    """
    return ejecutar_consulta(query, (instructor_id,), fetchall=True)


def obtener_por_id(alerta_id):
    query = """
        SELECT a.*, f.instructor_id AS ficha_instructor_id
        FROM alertas a JOIN fichas f ON a.ficha_id = f.id WHERE a.id = %s
    """
    return ejecutar_consulta(query, (alerta_id,), fetchone=True)


def contar_activas(instructor_id):
    query = """
        SELECT
            SUM(CASE WHEN a.estado = 'activa' THEN 1 ELSE 0 END) as total,
            SUM(CASE WHEN a.estado = 'activa' AND a.tipo = 'riesgo_alto' THEN 1 ELSE 0 END) as riesgo_alto,
            SUM(CASE WHEN a.estado = 'atendida' AND MONTH(a.created_at) = MONTH(CURRENT_DATE()) AND YEAR(a.created_at) = YEAR(CURRENT_DATE()) THEN 1 ELSE 0 END) as atendidas_mes
        FROM alertas a
        JOIN fichas f ON a.ficha_id = f.id
        WHERE f.instructor_id = %s
    """
    resultado = ejecutar_consulta(query, (instructor_id,), fetchone=True) or {}
    return {
        'total': int(resultado.get('total') or 0),
        'riesgo_alto': int(resultado.get('riesgo_alto') or 0),
        'atendidas_mes': int(resultado.get('atendidas_mes') or 0),
    }


def atender(alerta_id, nota):
    query = "UPDATE alertas SET estado = 'atendida', nota_seguimiento = %s WHERE id = %s"
    ejecutar_consulta(query, (nota, alerta_id), commit=True)
    return True


def evaluar_ficha(ficha_id):
    """Recalcula las alertas de todos los aprendices de una ficha. Retorna cuántas quedaron activas."""
    umbral_consec = _umbral('umbral_alerta_alta', 3)
    umbral_pct = _umbral('umbral_alerta_moderada', 10)

    aprendices = ejecutar_consulta(
        "SELECT aprendiz_id FROM ficha_aprendiz WHERE ficha_id = %s", (ficha_id,), fetchall=True) or []
    activas = 0
    for fila in aprendices:
        aid = fila['aprendiz_id']
        estados = ejecutar_consulta("""
            SELECT a.estado FROM asistencias a
            JOIN sesiones s ON a.sesion_id = s.id
            WHERE a.aprendiz_id = %s AND s.ficha_id = %s AND s.estado = 'cerrada'
            ORDER BY s.fecha DESC, s.hora_inicio DESC, s.id DESC
        """, (aid, ficha_id), fetchall=True) or []
        total = len(estados)
        if total == 0:
            continue
        ausentes = sum(1 for e in estados if e['estado'] == 'ausente')
        consecutivas = 0
        for e in estados:  # de la más reciente hacia atrás
            if e['estado'] == 'ausente':
                consecutivas += 1
            else:
                break
        pct = ausentes / total * 100

        tipo = descripcion = None
        riesgo = 0
        if consecutivas >= umbral_consec:
            tipo = 'riesgo_alto'
            riesgo = min(100, max(round(pct), 50 + 12 * consecutivas))
            descripcion = f'{consecutivas} inasistencias consecutivas ({ausentes} de {total} sesiones)'
        elif pct > umbral_pct:
            tipo = 'riesgo_moderado'
            riesgo = min(99, round(pct))
            descripcion = f'Inasistencia del {round(pct)} % ({ausentes} de {total} sesiones)'

        previa = ejecutar_consulta(
            "SELECT id FROM alertas WHERE aprendiz_id = %s AND ficha_id = %s AND estado = 'activa'",
            (aid, ficha_id), fetchone=True)
        if tipo:
            activas += 1
            if previa:
                ejecutar_consulta(
                    "UPDATE alertas SET tipo=%s, descripcion=%s, porcentaje_riesgo=%s WHERE id=%s",
                    (tipo, descripcion, riesgo, previa['id']), commit=True)
            else:
                ejecutar_consulta(
                    "INSERT INTO alertas (aprendiz_id, ficha_id, tipo, descripcion, porcentaje_riesgo, estado) "
                    "VALUES (%s,%s,%s,%s,%s,'activa')", (aid, ficha_id, tipo, descripcion, riesgo), commit=True)
        elif previa:
            ejecutar_consulta(
                "UPDATE alertas SET estado='atendida', nota_seguimiento=%s WHERE id=%s",
                ('Resuelta automáticamente: el aprendiz ya no cumple el criterio de riesgo.', previa['id']),
                commit=True)
    return activas
