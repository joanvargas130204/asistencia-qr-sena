"""
Prueba de extremo a extremo en un NAVEGADOR REAL (Chromium vía Playwright).

Levanta el servidor con una base SQLite temporal y recorre el flujo completo de los 3 roles:
  login instructor -> iniciar sesión -> QR visible y ESCANEABLE (se decodifica la imagen) ->
  aprendiz (móvil, contexto aparte) abre la URL del QR y registra -> aparece en vivo en la pantalla
  del instructor -> cierre (ausencias + alertas) -> historial/filtros/corrección/Excel ->
  alertas -> panel de administración (usuarios, fichas, auditoría, configuración).

Uso:   python tests/e2e_navegador.py [carpeta_capturas]
Sale con código 1 si algún paso falla. Genera capturas para la documentación.
"""
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.request

import cv2
import numpy as np
from playwright.sync_api import sync_playwright, expect

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PUERTO = int(os.environ.get('E2E_PORT', 5055))
BASE = f'http://127.0.0.1:{PUERTO}'
CAPTURAS = sys.argv[1] if len(sys.argv) > 1 else os.path.join(tempfile.gettempdir(), 'capturas')
os.makedirs(CAPTURAS, exist_ok=True)

resultados = []


def paso(nombre):
    def deco(fn):
        def run(*a, **k):
            try:
                fn(*a, **k)
                resultados.append((nombre, True, ''))
                print(f'  OK   {nombre}')
            except Exception as e:  # noqa: BLE001
                resultados.append((nombre, False, str(e)[:300]))
                print(f'  FALLA {nombre}: {str(e)[:300]}')
        return run
    return deco


def foto(page, nombre, **kw):
    page.wait_for_timeout(1400)  # deja terminar animaciones de entrada/contadores
    page.screenshot(path=os.path.join(CAPTURAS, f'{nombre}.png'), **kw)


def decodificar_qr(png_bytes):
    img = cv2.imdecode(np.frombuffer(png_bytes, np.uint8), cv2.IMREAD_COLOR)
    texto, _, _ = cv2.QRCodeDetector().detectAndDecode(img)
    return texto


def main():
    tmp = tempfile.mkdtemp()
    env = dict(os.environ, DB_BACKEND='sqlite', SQLITE_PATH=os.path.join(tmp, 'e2e.sqlite3'),
               SERVER_PUBLIC_URL=BASE, PORT=str(PUERTO), FLASK_DEBUG='False',
               SECRET_KEY='e2e-secret', QR_HMAC_SECRET='e2e-hmac')
    srv = subprocess.Popen([sys.executable, 'app.py'], cwd=RAIZ, env=env,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        for _ in range(60):
            try:
                if urllib.request.urlopen(f'{BASE}/salud', timeout=1).status == 200:
                    break
            except Exception:  # noqa: BLE001
                time.sleep(0.5)
        else:
            raise RuntimeError('El servidor no arrancó')

        with sync_playwright() as pw:
            nav = pw.chromium.launch()
            errores_js = []

            ctx_inst = nav.new_context(viewport={'width': 1366, 'height': 820}, accept_downloads=True)
            inst = ctx_inst.new_page()
            inst.on('pageerror', lambda e: errores_js.append(f'instructor: {e}'))
            inst.on('dialog', lambda d: d.accept())   # confirm() al cerrar sesión

            ctx_ap = nav.new_context(**pw.devices['Pixel 7'])
            ap = ctx_ap.new_page()
            ap.on('pageerror', lambda e: errores_js.append(f'aprendiz: {e}'))

            estado = {}

            @paso('01 Login inválido muestra error')
            def _():
                inst.goto(f'{BASE}/login')
                foto(inst, '01-login')
                inst.fill('#documento', '1075000002'); inst.fill('#password', 'incorrecta')
                inst.click('button[type=submit]')
                expect(inst.locator('.flash-error')).to_contain_text('Credenciales inválidas')
            _()

            @paso('02 Login instructor lleva a "Generar sesión"')
            def _():
                inst.fill('#documento', '1075000002'); inst.fill('#password', 'sena2026')
                inst.click('button[type=submit]')
                inst.wait_for_url('**/instructor/sesion')
                expect(inst.locator('h1')).to_contain_text('Generar sesión')
                foto(inst, '02-instructor-inicio')
            _()

            @paso('03 Iniciar sesión de asistencia muestra QR activo')
            def _():
                inst.select_option('#ficha_id', index=0)
                inst.click('#form-generar-sesion button[type=submit]')
                expect(inst.locator('.pulse-badge')).to_contain_text('Sesión activa')
                inst.wait_for_function("document.getElementById('qr-imagen').src.startsWith('data:image/png')")
            _()

            @paso('04 El QR mostrado es escaneable y contiene la URL con código firmado')
            def _():
                inst.wait_for_timeout(1500)
                png = inst.locator('#qr-code-box').screenshot()
                url = decodificar_qr(png)
                assert url.startswith(f'{BASE}/aprendiz/escanear?codigo='), f'QR decodificado: {url!r}'
                estado['url_qr'] = url
                estado['codigo'] = url.split('codigo=')[1]
                assert re.fullmatch(r'\d+-\d+-[0-9A-F]{8}', estado['codigo'])
                expect(inst.locator('#qr-codigo')).to_have_text(re.compile(r'\d+-\d+-[0-9A-F]{8}'))
                foto(inst, '03-instructor-qr-activo')
            _()

            @paso('05 Aprendiz (móvil) abre el enlace del QR con el código precargado')
            def _():
                ap.goto(estado['url_qr'])
                expect(ap.locator('#input-codigo')).to_have_value(estado['codigo'])
                foto(ap, '04-aprendiz-formulario')
            _()

            @paso('06 Validación en el formulario: nombre inválido es rechazado')
            def _():
                ap.fill('#input-documento', '1075342198'); ap.fill('#input-nombre', 'X1 Y2')
                ap.click('#form-confirmar button[type=submit]')
                expect(ap.locator('#error-message')).to_contain_text('solo letras')
                ap.reload()
            _()

            @paso('07 Autocompletado del nombre al digitar una cédula conocida')
            def _():
                ap.fill('#input-documento', '1075342198')
                ap.wait_for_function("document.getElementById('input-nombre').value.length > 3", timeout=5000)
                expect(ap.locator('#input-nombre')).to_have_value('Juan Esteban Perdomo')
            _()

            @paso('08 Aprendiz confirma asistencia -> pantalla de éxito')
            def _():
                ap.click('#form-confirmar button[type=submit]')
                expect(ap.locator('#view-success')).to_be_visible()
                expect(ap.locator('#result-detail')).to_contain_text('Juan Esteban Perdomo')
                expect(ap.locator('#result-detail')).to_contain_text('2830145')
                foto(ap, '05-aprendiz-exito')
            _()

            @paso('09 Registrar de nuevo el mismo aprendiz se bloquea (anti-duplicado)')
            def _():
                ap.click('text=Registrar a otro aprendiz')
                ap.fill('#input-documento', '1075342198'); ap.fill('#input-nombre', 'Juan Esteban Perdomo')
                ap.fill('#input-codigo', estado['codigo'])
                ap.click('#form-confirmar button[type=submit]')
                expect(ap.locator('#error-message')).to_contain_text('Ya registraste')
            _()

            @paso('10 Aprendiz nuevo se auto-registra (nombre con tilde y ñ)')
            def _():
                ap.click('text=Volver a intentar')
                ap.fill('#input-documento', '1099887766'); ap.fill('#input-nombre', 'Ñusta María Peña')
                ap.fill('#input-codigo', estado['codigo'])
                ap.click('#form-confirmar button[type=submit]')
                expect(ap.locator('#view-success')).to_be_visible()
            _()

            @paso('11 Código falso/expirado muestra "El QR se actualizó"')
            def _():
                ap.click('text=Registrar a otro aprendiz')
                ap.fill('#input-documento', '1075361027'); ap.fill('#input-nombre', 'Laura Sofia Trujillo')
                ap.fill('#input-codigo', '1-1-DEADBEEF')
                ap.click('#form-confirmar button[type=submit]')
                expect(ap.locator('#view-expired')).to_be_visible()
            _()

            @paso('12 Pantalla del instructor muestra los registros EN VIVO (polling)')
            def _():
                inst.wait_for_function("document.querySelectorAll('#lista-asistentes .attend-row').length >= 2", timeout=15000)
                expect(inst.locator('#lista-asistentes')).to_contain_text('Juan Esteban Perdomo')
                expect(inst.locator('#lista-asistentes')).to_contain_text('Ñusta María Peña')
                foto(inst, '06-instructor-en-vivo')
            _()

            @paso('13 Modo proyector: pantalla completa y salir')
            def _():
                inst.click('text=Modo Proyector')
                expect(inst.locator('.qr-card.fullscreen-qr-mode')).to_be_visible()
                foto(inst, '07-modo-proyector')
                inst.click('#close-proyector-btn')
                expect(inst.locator('.qr-card.fullscreen-qr-mode')).to_have_count(0)
            _()

            @paso('14 Cerrar sesión consolida ausencias y vuelve al inicio')
            def _():
                inst.click('.qr-card form button[type=submit]')
                inst.wait_for_url('**/instructor/sesion')
                expect(inst.locator('.pulse-badge')).to_have_count(0)
            _()

            @paso('15 Con la sesión cerrada, el aprendiz ya no puede registrarse')
            def _():
                ap.click('text=Actualizar código')          # desde la vista "QR se actualizó"
                ap.fill('#input-codigo', estado['codigo'])
                ap.click('#form-confirmar button[type=submit]')
                expect(ap.locator('#error-message')).to_contain_text('cerrada')
            _()

            @paso('16 Historial: métricas, filtro por búsqueda y por estado')
            def _():
                inst.goto(f'{BASE}/instructor/historial')
                foto(inst, '08-historial', full_page=True)
                inst.goto(f'{BASE}/instructor/historial?q=Cristian')
                expect(inst.locator('table.data').first).to_contain_text('Cristian David Muñoz')
                inst.goto(f'{BASE}/instructor/historial?estado=ausente')
                expect(inst.locator('table.data').first).to_contain_text('Ausente')
            _()

            @paso('17 Corregir una asistencia desde el historial (modal/panel) y queda "Corregido"')
            def _():
                inst.goto(f'{BASE}/instructor/historial?q=Valentina')
                inst.locator('.toggle-corregir-btn').first.click()
                panel = inst.locator('.corregir-panel.open')
                expect(panel).to_be_visible()
                panel.locator('select[name=estado]').select_option('corregido')
                panel.locator('[name=motivo]').fill('Prueba E2E: justificación presentada')
                panel.locator('button[type=submit]').click()
                inst.wait_for_load_state()
                expect(inst.locator('table.data').first).to_contain_text('Corregido')
            _()

            @paso('18 Exportar a Excel descarga un .xlsx válido')
            def _():
                with inst.expect_download() as d:
                    inst.goto(f'{BASE}/instructor/historial')
                    inst.locator('button:has-text("Exportar Excel")').first.click()
                ruta = d.value.path()
                assert open(ruta, 'rb').read(2) == b'PK', 'no es un xlsx'
                assert d.value.suggested_filename.endswith('.xlsx')
            _()

            @paso('19 Alertas de deserción: riesgo alto visible y se puede atender con nota')
            def _():
                inst.goto(f'{BASE}/instructor/alertas')
                expect(inst.locator('body')).to_contain_text('Cristian David Muñoz')
                foto(inst, '09-alertas', full_page=True)
                inst.locator('.toggle-note-btn').first.click()
                caja = inst.locator('.note-box.open textarea').first
                caja.fill('Llamada realizada, se acuerda plan de rescate')
                inst.locator('.note-box.open button[type=submit]').first.click()
                inst.wait_for_load_state()
                expect(inst.locator('body')).to_contain_text('atendida', ignore_case=True)
            _()

            @paso('20 Modo oscuro alterna y persiste')
            def _():
                inst.goto(f'{BASE}/instructor/sesion')
                inst.click('#theme-toggle-btn')
                assert inst.evaluate("document.documentElement.getAttribute('data-theme')") == 'dark'
                foto(inst, '10-modo-oscuro')
                inst.click('#theme-toggle-btn')
            _()

            @paso('21 Instructor no puede entrar al panel de administración (403)')
            def _():
                r = inst.goto(f'{BASE}/admin/panel')
                assert r.status == 403
            _()

            @paso('22 Cerrar sesión del instructor')
            def _():
                inst.goto(f'{BASE}/logout')
                inst.wait_for_url('**/login')
            _()

            @paso('23 Administrador: panel con métricas y las 5 pestañas')
            def _():
                inst.fill('#documento', '1075000001'); inst.fill('#password', 'sena2026')
                inst.click('button[type=submit]')
                inst.wait_for_url('**/admin/panel')
                foto(inst, '11-admin-dashboard', full_page=True)
                for tab in ('fichas', 'usuarios', 'auditoria', 'config'):
                    inst.goto(f'{BASE}/admin/panel?tab={tab}')
                    expect(inst.locator(f'#admin-{tab}')).to_be_visible()
            _()

            @paso('24 Administrador crea un usuario y aparece en la lista')
            def _():
                inst.goto(f'{BASE}/admin/panel?tab=usuarios')
                inst.locator('button:has-text("Nuevo usuario"), button:has-text("Crear usuario"), button:has-text("Nuevo")').first.click()
                inst.fill('#usr-nombre', 'Instructor Prueba E2E') if inst.locator('#usr-nombre').count() else None
                inst.locator('#modal-crear-usuario input[name=nombre], .modal-backdrop.open input[name=nombre]').first.fill('Instructor Prueba E2E')
                inst.locator('.modal-backdrop.open input[name=documento]').first.fill('1066123456')
                inst.locator('.modal-backdrop.open input[name=password]').first.fill('claveSegura123')
                inst.locator('.modal-backdrop.open select[name=rol]').first.select_option('instructor')
                inst.locator('.modal-backdrop.open button[type=submit]').first.click()
                inst.wait_for_load_state()
                expect(inst.locator('body')).to_contain_text('Instructor Prueba E2E')
                foto(inst, '12-admin-usuarios', full_page=True)
            _()

            @paso('25 Auditoría registra los eventos (sesión, asistencia, login)')
            def _():
                inst.goto(f'{BASE}/admin/panel?tab=auditoria')
                txt = inst.locator('#admin-auditoria').inner_text()
                for esperado in ('ASISTENCIA_REGISTRADA', 'SESION_CERRADA', 'LOGIN'):
                    assert esperado in txt, f'falta {esperado} en auditoría'
                foto(inst, '13-admin-auditoria', full_page=True)
            _()

            @paso('26 Aprendiz con cuenta: login y su historial personal')
            def _():
                ap.goto(f'{BASE}/logout')
                ap.fill('#documento', '1075342198'); ap.fill('#password', 'sena2026')
                ap.click('button[type=submit]')
                ap.wait_for_url('**/aprendiz/historial')
                expect(ap.locator('body')).to_contain_text('Historial', ignore_case=True)
                foto(ap, '14-aprendiz-historial', full_page=True)
            _()

            @paso('27 Sin errores de JavaScript en ninguna pantalla')
            def _():
                assert not errores_js, errores_js
            _()

            nav.close()
    finally:
        srv.terminate()
        try:
            srv.wait(5)
        except Exception:  # noqa: BLE001
            srv.kill()

    fallos = [r for r in resultados if not r[1]]
    print(f'\n{len(resultados) - len(fallos)}/{len(resultados)} pasos OK  |  capturas en {CAPTURAS}')
    sys.exit(1 if fallos else 0)


if __name__ == '__main__':
    main()
