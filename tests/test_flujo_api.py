"""Pruebas de extremo a extremo a nivel HTTP (sin navegador): reglas de negocio y seguridad."""
import re
import time

import pytest

from controllers.seguridad import generar_codigo_qr, verificar_codigo_qr
from config import Config
from models import alerta, asistencia
from models.db import ejecutar_consulta

DIANA, JAVIER, ADMIN, APRENDIZ = '1075000002', '1075000003', '1075000001', '1075342198'


def abrir_sesion(cli, ficha_id=1):
    assert cli.login(DIANA).status_code == 302
    r = cli.post('/instructor/sesion/generar', {'ficha_id': ficha_id})
    assert r.status_code == 302
    return ejecutar_consulta("SELECT * FROM sesiones WHERE estado='activa'", fetchone=True)


def codigo(sesion_id):
    return generar_codigo_qr(sesion_id, Config.QR_HMAC_SECRET)


# ---------------------------------------------------------------- QR / HMAC
def test_qr_valido_y_rotacion():
    c = generar_codigo_qr(7, Config.QR_HMAC_SECRET)
    assert verificar_codigo_qr(c, Config.QR_HMAC_SECRET) == 7


def test_qr_manipulado_o_expirado_se_rechaza():
    sid, periodo, firma = generar_codigo_qr(7, Config.QR_HMAC_SECRET).split('-')
    assert verificar_codigo_qr(f'8-{periodo}-{firma}', Config.QR_HMAC_SECRET) is None      # otra sesión
    assert verificar_codigo_qr(f'{sid}-{periodo}-AAAAAAAA', Config.QR_HMAC_SECRET) is None  # firma falsa
    viejo = int(periodo) - 5
    import hmac, hashlib
    f = hmac.new(Config.QR_HMAC_SECRET.encode(), f'{sid}-{viejo}'.encode(), hashlib.sha256).hexdigest()[:8].upper()
    assert verificar_codigo_qr(f'{sid}-{viejo}-{f}', Config.QR_HMAC_SECRET) is None          # expirado
    assert verificar_codigo_qr('basura', Config.QR_HMAC_SECRET) is None


# ---------------------------------------------------------------- Autenticación / acceso
def test_rutas_protegidas_redirigen_a_login(cliente):
    for ruta in ('/instructor/sesion', '/admin/panel', '/aprendiz/historial'):
        r = cliente.c.get(ruta)
        assert r.status_code == 302 and '/login' in r.headers['Location']


def test_login_invalido_y_roles(cliente):
    assert cliente.login(DIANA, 'mala').status_code == 401
    cliente.login(DIANA)
    assert cliente.c.get('/admin/panel').status_code == 403          # instructor no entra al admin
    assert cliente.c.get('/instructor/sesion').status_code == 200


def test_login_fuerza_bruta_se_bloquea(cliente):
    codigos = [cliente.login(DIANA, 'x').status_code for _ in range(10)]
    assert 429 in codigos


def test_open_redirect_bloqueado(cliente):
    t = cliente.token()
    for malo in ('//evil.com', 'https://evil.com', '/\\evil.com'):
        r = cliente.c.post(f'/login?next={malo}', data={'documento': DIANA, 'password': 'sena2026', 'csrf_token': t})
        assert r.status_code == 302 and 'evil' not in r.headers['Location']
        cliente.c.get('/logout')
        t = cliente.token()


def test_csrf_obligatorio(cliente):
    r = cliente.c.post('/login', data={'documento': DIANA, 'password': 'sena2026'})
    assert r.status_code == 400


# ---------------------------------------------------------------- Flujo principal
def test_flujo_completo_asistencia_cierre_y_alertas(cliente, app):
    sesion = abrir_sesion(cliente)
    sid = sesion['id']

    # API del QR entrega imagen PNG base64 y código verificable
    r = cliente.c.get('/instructor/sesion/qr').get_json()
    assert r['imagen_base64'].startswith('iVBOR') and verificar_codigo_qr(r['codigo'], Config.QR_HMAC_SECRET) == sid

    # Aprendiz (otro navegador, sin sesión) registra asistencia
    ap = type(cliente)(app)
    res = ap.post_json('/aprendiz/confirmar', {'codigo': codigo(sid), 'documento': APRENDIZ, 'nombre': 'Juan Esteban Perdomo'}).get_json()
    assert res['exito'], res
    # duplicado
    res2 = ap.post_json('/aprendiz/confirmar', {'codigo': codigo(sid), 'documento': APRENDIZ, 'nombre': 'Juan Esteban Perdomo'}).get_json()
    assert not res2['exito'] and 'Ya registraste' in res2['mensaje']

    # Aprendiz nuevo (auto-registro, cuenta sin contraseña conocida)
    res3 = ap.post_json('/aprendiz/confirmar', {'codigo': codigo(sid), 'documento': '1099887766', 'nombre': 'Pedro Pablo Nuevo'}).get_json()
    assert res3['exito']
    nuevo = ejecutar_consulta("SELECT * FROM usuarios WHERE documento='1099887766'", fetchone=True)
    assert nuevo['rol'] == 'aprendiz'
    assert ap.login('1099887766', 'sena2026').status_code == 401   # no hay contraseña por defecto

    # Lista en vivo del instructor
    en_vivo = cliente.c.get('/instructor/sesion/registros').get_json()
    assert {x['documento'] for x in en_vivo['registros']} == {APRENDIZ, '1099887766'}

    # Cierre: los 10 aprendices que faltaron quedan 'ausente' (los 11 de demo menos 1) + el nuevo presente
    cliente.post('/instructor/sesion/cerrar', {'sesion_id': sid})
    estados = ejecutar_consulta("SELECT estado, COUNT(*) n FROM asistencias WHERE sesion_id=%s GROUP BY estado", (sid,), fetchall=True)
    mapa = {e['estado']: e['n'] for e in estados}
    assert mapa == {'presente': 2, 'ausente': 10}
    # Tras cerrar ya no se acepta registro
    tarde = ap.post_json('/aprendiz/confirmar', {'codigo': codigo(sid), 'documento': '1075361027', 'nombre': 'Laura Sofia Trujillo'}).get_json()
    assert not tarde['exito'] and 'cerrada' in tarde['mensaje']


def test_alertas_rn07_riesgo_alto_y_moderado(app):
    from models.alerta import obtener_por_instructor
    inst = ejecutar_consulta("SELECT id FROM usuarios WHERE documento=%s", (DIANA,), fetchone=True)['id']
    alertas = {a['aprendiz_documento']: a for a in obtener_por_instructor(inst)}
    assert alertas['1075455310']['tipo'] == 'riesgo_alto'            # Cristian: faltas consecutivas
    assert alertas['1075433410']['tipo'] == 'riesgo_moderado'        # Andrés 25 %
    assert '1075342198' not in alertas                               # sin faltas, sin alerta


def test_alerta_se_resuelve_al_corregir(cliente):
    cliente.login(DIANA)
    reg = ejecutar_consulta("""SELECT a.id FROM asistencias a JOIN usuarios u ON u.id=a.aprendiz_id
                               WHERE u.documento='1075420981' AND a.estado='ausente'""", fetchone=True)
    cliente.post('/instructor/historial/corregir', {'asistencia_id': reg['id'], 'estado': 'corregido', 'motivo': 'Excusa'})
    activa = ejecutar_consulta("""SELECT COUNT(*) n FROM alertas al JOIN usuarios u ON u.id=al.aprendiz_id
                                  WHERE u.documento='1075420981' AND al.estado='activa'""", fetchone=True)
    assert activa['n'] == 0


def test_atender_alerta_requiere_nota_y_propiedad(cliente):
    cliente.login(JAVIER)  # instructor que NO es dueño de la ficha
    al = ejecutar_consulta("SELECT id FROM alertas WHERE estado='activa' LIMIT 1", fetchone=True)
    cliente.post('/instructor/alertas/atender', {'alerta_id': al['id'], 'nota': 'x'})
    assert ejecutar_consulta("SELECT estado FROM alertas WHERE id=%s", (al['id'],), fetchone=True)['estado'] == 'activa'


# ---------------------------------------------------------------- Seguridad
def test_instructor_ajeno_no_puede_corregir(cliente):
    cliente.login(JAVIER)
    reg = ejecutar_consulta("SELECT id, estado FROM asistencias LIMIT 1", fetchone=True)
    cliente.post('/instructor/historial/corregir', {'asistencia_id': reg['id'], 'estado': 'ausente', 'motivo': 'x'})
    assert ejecutar_consulta("SELECT estado FROM asistencias WHERE id=%s", (reg['id'],), fetchone=True)['estado'] == reg['estado']


def test_estado_invalido_rechazado(cliente):
    cliente.login(DIANA)
    reg = ejecutar_consulta("SELECT id, estado FROM asistencias WHERE estado='presente' LIMIT 1", fetchone=True)
    cliente.post('/instructor/historial/corregir', {'asistencia_id': reg['id'], 'estado': 'hackeado'})
    assert ejecutar_consulta("SELECT estado FROM asistencias WHERE id=%s", (reg['id'],), fetchone=True)['estado'] == 'presente'


def test_cedula_de_instructor_no_puede_registrar_ni_loguear(cliente, app):
    sid = abrir_sesion(cliente)['id']
    ap = type(cliente)(app)
    r = ap.post_json('/aprendiz/confirmar', {'codigo': codigo(sid), 'documento': DIANA, 'nombre': 'Diana Rojas'}).get_json()
    assert not r['exito'] and 'no está habilitado' in r['mensaje']
    assert ap._sess().get('user_id') is None


def test_registro_exitoso_no_inicia_sesion(cliente, app):
    sid = abrir_sesion(cliente)['id']
    ap = type(cliente)(app)
    ap.post_json('/aprendiz/confirmar', {'codigo': codigo(sid), 'documento': APRENDIZ, 'nombre': 'Juan Esteban Perdomo'})
    assert ap._sess().get('user_id') is None
    assert ap.c.get('/aprendiz/historial').status_code == 302


def test_documento_y_nombre_validados(cliente, app):
    sid = abrir_sesion(cliente)['id']
    ap = type(cliente)(app)
    assert ap.post_json('/aprendiz/confirmar', {'codigo': codigo(sid), 'documento': "1'; DROP", 'nombre': 'Juan Perez'}).status_code == 400
    assert ap.post_json('/aprendiz/confirmar', {'codigo': codigo(sid), 'documento': APRENDIZ, 'nombre': '<script>alert(1)</script>'}).status_code == 400


def test_confirmar_sin_csrf_falla(cliente, app):
    sid = abrir_sesion(cliente)['id']
    ap = type(cliente)(app)
    r = ap.c.post('/aprendiz/confirmar', json={'codigo': codigo(sid), 'documento': APRENDIZ, 'nombre': 'Juan Perez'})
    assert r.status_code == 400


def test_validacion_de_red(cliente, app, monkeypatch):
    monkeypatch.setattr(Config, 'VALIDAR_RED', True)
    sid = abrir_sesion(cliente)['id']
    ap = type(cliente)(app)
    # el cliente de pruebas llega como 127.0.0.1; la sesión se creó desde la misma IP -> permitido
    assert ap.post_json('/aprendiz/confirmar', {'codigo': codigo(sid), 'documento': APRENDIZ, 'nombre': 'Juan Esteban Perdomo'}).get_json()['exito']
    ejecutar_consulta("UPDATE sesiones SET ip_instructor='10.9.8.7' WHERE id=%s", (sid,), commit=True)
    r = ap.post_json('/aprendiz/confirmar', {'codigo': codigo(sid), 'documento': '1075361027', 'nombre': 'Laura Sofia Trujillo'}).get_json()
    assert not r['exito'] and 'misma red' in r['mensaje']


def test_xff_falsificado_no_cuenta(cliente, app, monkeypatch):
    monkeypatch.setattr(Config, 'VALIDAR_RED', True)
    sid = abrir_sesion(cliente)['id']
    ejecutar_consulta("UPDATE sesiones SET ip_instructor='10.9.8.7' WHERE id=%s", (sid,), commit=True)
    ap = type(cliente)(app)
    t = ap.token('/aprendiz/escanear')
    r = ap.c.post('/aprendiz/confirmar', json={'codigo': codigo(sid), 'documento': APRENDIZ, 'nombre': 'Juan Esteban Perdomo'},
                  headers={'X-CSRF-Token': t, 'X-Forwarded-For': '10.9.8.200'}).get_json()
    assert not r['exito']


def test_admin_crud_y_validaciones(cliente):
    cliente.login(ADMIN)
    cliente.post('/admin/usuarios/crear', {'nombre': 'Nuevo Instructor', 'documento': '1088000111', 'password': 'claveSegura1', 'rol': 'instructor'})
    assert ejecutar_consulta("SELECT rol FROM usuarios WHERE documento='1088000111'", fetchone=True)['rol'] == 'instructor'
    cliente.post('/admin/usuarios/crear', {'nombre': 'Malo', 'documento': '1088000112', 'password': 'corta', 'rol': 'instructor'})
    assert ejecutar_consulta("SELECT 1 FROM usuarios WHERE documento='1088000112'", fetchone=True) is None
    cliente.post('/admin/usuarios/crear', {'nombre': 'Malo', 'documento': '1088000113', 'password': 'claveSegura1', 'rol': 'root'})
    assert ejecutar_consulta("SELECT 1 FROM usuarios WHERE documento='1088000113'", fetchone=True) is None
    # el admin no puede degradarse a sí mismo
    yo = ejecutar_consulta("SELECT id FROM usuarios WHERE documento=%s", (ADMIN,), fetchone=True)['id']
    cliente.post(f'/admin/usuarios/editar/{yo}', {'rol': 'aprendiz'})
    assert ejecutar_consulta("SELECT rol FROM usuarios WHERE id=%s", (yo,), fetchone=True)['rol'] == 'admin'
    # configuración: solo claves y rangos válidos
    cliente.post('/admin/config/guardar', {'umbral_alerta_alta': '4'})
    assert ejecutar_consulta("SELECT valor FROM configuracion WHERE clave='umbral_alerta_alta'", fetchone=True)['valor'] == '4'
    cliente.post('/admin/config/guardar', {'umbral_alerta_alta': '999'})
    assert ejecutar_consulta("SELECT valor FROM configuracion WHERE clave='umbral_alerta_alta'", fetchone=True)['valor'] == '4'


def test_panel_admin_y_exportacion(cliente):
    cliente.login(ADMIN)
    for t in ('dashboard', 'fichas', 'usuarios', 'auditoria', 'config'):
        assert cliente.c.get(f'/admin/panel?tab={t}').status_code == 200
    cliente.c.get('/logout')
    cliente.login(DIANA)
    r = cliente.c.get('/instructor/historial/exportar')
    assert r.status_code == 200 and r.data[:2] == b'PK'              # .xlsx válido (zip)


def test_excel_neutraliza_formulas(cliente, app):
    from io import BytesIO
    import openpyxl
    ejecutar_consulta("UPDATE usuarios SET nombre='=HYPERLINK(\"http://x\",\"a\")' WHERE documento=%s", (APRENDIZ,), commit=True)
    cliente.login(DIANA)
    wb = openpyxl.load_workbook(BytesIO(cliente.c.get(f'/instructor/historial/exportar?q={APRENDIZ}').data))
    celdas = [c.value for fila in wb.active.iter_rows(min_row=8) for c in fila if isinstance(c.value, str)]
    assert not any(v.startswith('=') for v in celdas)


def test_xss_en_nombre_no_se_ejecuta_en_historial(cliente):
    ejecutar_consulta("UPDATE usuarios SET nombre=%s WHERE documento=%s", ('<img src=x onerror=alert(1)>', APRENDIZ), commit=True)
    cliente.login(DIANA)
    html = cliente.c.get('/instructor/historial').get_data(as_text=True)
    assert '<img src=x onerror' not in html


def test_cabeceras_y_salud(cliente):
    r = cliente.c.get('/login')
    assert r.headers['X-Frame-Options'] == 'DENY' and r.headers['X-Content-Type-Options'] == 'nosniff'
    assert cliente.c.get('/salud').get_json()['estado'] == 'ok'
    assert cliente.c.get('/no-existe').status_code == 404


def test_historial_filtros_y_paginacion(cliente):
    cliente.login(DIANA)
    assert 'Cristian' in cliente.c.get('/instructor/historial?q=Cristian').get_data(as_text=True)
    assert cliente.c.get('/instructor/historial?estado=ausente&pagina=2').status_code == 200
    assert cliente.c.get('/instructor/historial?pagina=abc').status_code == 200
    assert cliente.c.get("/instructor/historial?q=' OR 1=1 --").status_code == 200


def test_aprendiz_historial_propio(cliente):
    assert cliente.login(APRENDIZ).status_code == 302
    html = cliente.c.get('/aprendiz/historial').get_data(as_text=True)
    assert cliente.c.get('/aprendiz/historial').status_code == 200 and 'Perdomo' in html or 'Historial' in html
