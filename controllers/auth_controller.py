import secrets
from functools import wraps
from urllib.parse import urlparse

from flask import Blueprint, abort, redirect, render_template, request, session, url_for

from controllers.seguridad import limitar, obtener_ip_real
from models import auditoria, usuario

auth_bp = Blueprint('auth', __name__)

DESTINO_POR_ROL = {
    'instructor': 'instructor.sesion',
    'admin': 'admin.panel',
    'aprendiz': 'aprendiz.historial',
}


def requiere_rol(*roles):
    def decorator(f):
        @wraps(f)
        def decorated_function(*args, **kwargs):
            if 'user_id' not in session:
                return redirect(url_for('auth.login', next=request.full_path.rstrip('?')))
            if session.get('rol') not in roles:
                abort(403)
            return f(*args, **kwargs)
        return decorated_function
    return decorator


def _next_seguro(destino):
    """Solo se aceptan rutas internas (evita open redirect: //evil.com, https://evil.com, \\evil)."""
    if not destino or not destino.startswith('/') or destino.startswith('//') or '\\' in destino:
        return None
    partes = urlparse(destino)
    return destino if not partes.netloc and not partes.scheme else None


@auth_bp.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        documento = (request.form.get('documento') or '').strip()
        password = request.form.get('password') or ''
        ip = obtener_ip_real(request)

        # Fuerza bruta: 8 intentos / 5 min por IP+documento y 30 / 5 min por IP
        if limitar(f'login:{ip}:{documento}', 8, 300) or limitar(f'login-ip:{ip}', 30, 300):
            auditoria.registrar(None, ip, 'LOGIN', 'fallido', f'Bloqueo temporal por exceso de intentos (doc {documento[:20]})')
            return render_template('login.html', error='Demasiados intentos fallidos. Espera 5 minutos.'), 429

        user = usuario.autenticar(documento, password)
        if not user:
            auditoria.registrar(None, ip, 'LOGIN', 'fallido', f'Credenciales inválidas (doc {documento[:20]})')
            return render_template('login.html', error='Credenciales inválidas'), 401

        session.clear()  # evita fijación de sesión
        session['_csrf'] = secrets.token_urlsafe(32)  # token nuevo tras el login
        session.permanent = True
        session['user_id'] = user['id']
        session['rol'] = user['rol']
        session['nombre'] = user['nombre']
        session['documento'] = user.get('documento', '')
        session['iniciales'] = ''.join(n[0] for n in user['nombre'].split()[:2]).upper()
        auditoria.registrar(user['id'], ip, 'LOGIN', 'exitoso', f'Inicio de sesión ({user["rol"]})')

        siguiente = _next_seguro(request.args.get('next'))
        if siguiente:
            return redirect(siguiente)
        return redirect(url_for(DESTINO_POR_ROL.get(user['rol'], 'auth.login')))

    return render_template('login.html')


@auth_bp.route('/logout', methods=['GET', 'POST'])
def logout():
    session.clear()
    return redirect(url_for('auth.login'))
