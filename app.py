import hmac
import logging
import os
import secrets
import time

from flask import Flask, abort, jsonify, redirect, render_template, request, session, url_for

from config import Config
from models.db import DatabaseConnectionError


def _configurar_zona_horaria(tz):
    """Las fechas/horas de sesiones y reportes usan la hora local de Colombia."""
    os.environ['TZ'] = tz
    if hasattr(time, 'tzset'):
        time.tzset()


def crear_app(config_extra=None):
    _configurar_zona_horaria(Config.TZ)

    app = Flask(__name__, template_folder='views', static_folder='static')
    app.config.from_object(Config)
    if config_extra:
        app.config.update(config_extra)

    if app.config.get('TRUST_PROXY'):
        from werkzeug.middleware.proxy_fix import ProxyFix
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

    # --- Blueprints -------------------------------------------------------
    from controllers.auth_controller import auth_bp
    from controllers.instructor_controller import instructor_bp
    from controllers.aprendiz_controller import aprendiz_bp
    from controllers.admin_controller import admin_bp

    for bp in (auth_bp, instructor_bp, aprendiz_bp, admin_bp):
        app.register_blueprint(bp)

    # --- Rutas base -------------------------------------------------------
    @app.route('/')
    def index():
        if 'user_id' in session:
            destino = {'instructor': 'instructor.sesion', 'admin': 'admin.panel',
                       'aprendiz': 'aprendiz.escanear'}.get(session.get('rol'))
            if destino:
                return redirect(url_for(destino))
        return redirect(url_for('auth.login'))

    @app.route('/salud')
    def salud():
        """Chequeo de salud para despliegue (Render, balanceadores, monitoreo)."""
        from models.db import ejecutar_consulta, motor
        try:
            ejecutar_consulta('SELECT 1 AS ok', fetchone=True)
            return jsonify({'estado': 'ok', 'base_de_datos': motor()})
        except Exception as e:  # noqa: BLE001
            app.logger.error('Healthcheck falló: %s', e)
            return jsonify({'estado': 'error'}), 503

    # --- CSRF: token por sesión, exigido en todo POST/PUT/PATCH/DELETE -----
    def csrf_token():
        if '_csrf' not in session:
            session['_csrf'] = secrets.token_urlsafe(32)
        return session['_csrf']

    @app.before_request
    def verificar_csrf():
        if request.method in ('POST', 'PUT', 'PATCH', 'DELETE'):
            esperado = session.get('_csrf')
            recibido = request.headers.get('X-CSRF-Token') or request.form.get('csrf_token')
            if not esperado or not recibido or not hmac.compare_digest(str(esperado), str(recibido)):
                if request.is_json or request.path.startswith('/aprendiz/confirmar'):
                    return jsonify({'exito': False, 'mensaje': 'Sesión de seguridad vencida. Recarga la página e inténtalo de nuevo.', 'datos': {}}), 400
                abort(400, description='Token CSRF inválido o ausente. Recarga la página e inténtalo de nuevo.')

    @app.after_request
    def cabeceras_seguridad(resp):
        resp.headers.setdefault('X-Content-Type-Options', 'nosniff')
        resp.headers.setdefault('X-Frame-Options', 'DENY')
        resp.headers.setdefault('Referrer-Policy', 'same-origin')
        resp.headers.setdefault('Permissions-Policy', 'camera=(self), geolocation=(), microphone=()')
        if request.endpoint in ('instructor.api_qr', 'instructor.registros_sesion') or \
                (request.endpoint or '').startswith(('admin.', 'instructor.', 'aprendiz.historial')):
            resp.headers['Cache-Control'] = 'no-store'
        return resp

    @app.context_processor
    def inyectar_contexto():
        return {
            'csrf_token': csrf_token,
            'usuario_actual': {
                'id': session.get('user_id'),
                'nombre': session.get('nombre'),
                'documento': session.get('documento'),
                'rol': session.get('rol'),
                'iniciales': session.get('iniciales', ''),
            } if 'user_id' in session else None,
        }

    # --- Errores ----------------------------------------------------------
    def _error(codigo, titulo, detalle):
        if request.path.startswith(('/instructor/sesion/qr', '/instructor/sesion/registros', '/aprendiz/')) \
                and request.accept_mimetypes.best == 'application/json':
            return jsonify({'error': titulo}), codigo
        return render_template('error.html', codigo=codigo, titulo=titulo, detalle=detalle), codigo

    @app.errorhandler(400)
    def e400(e):
        return _error(400, 'Solicitud no válida', getattr(e, 'description', '') or 'La solicitud no pudo procesarse.')

    @app.errorhandler(403)
    def e403(e):
        return _error(403, 'Acceso denegado', 'Tu rol no tiene permiso para ver esta sección.')

    @app.errorhandler(404)
    def e404(e):
        return _error(404, 'Página no encontrada', 'La dirección no existe o fue movida.')

    @app.errorhandler(429)
    def e429(e):
        return _error(429, 'Demasiados intentos', 'Espera un momento antes de volver a intentarlo.')

    @app.errorhandler(DatabaseConnectionError)
    def handle_db_error(e):
        app.logger.error('Database error: %s', e)
        detalle = str(e) if app.config.get('DEBUG') else 'No fue posible conectar con la base de datos.'
        return render_template('error.html', codigo=500, titulo='Servicio no disponible', detalle=detalle), 500

    @app.errorhandler(500)
    def e500(e):
        return render_template('error.html', codigo=500, titulo='Error interno',
                               detalle='Ocurrió un problema inesperado. Intenta de nuevo.'), 500

    if not os.environ.get('SECRET_KEY'):
        logging.getLogger(__name__).warning(
            'SECRET_KEY no definida en el entorno: se usa una clave generada y guardada en instance/. '
            'En producción define SECRET_KEY y QR_HMAC_SECRET.')
    return app


# Exponer la aplicación a nivel de módulo para Gunicorn
app = crear_app()

if __name__ == '__main__':
    app.run(debug=app.config.get('DEBUG', False), host='0.0.0.0',
            port=int(os.environ.get('PORT', 5000)))
