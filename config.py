import os
import secrets
from dotenv import load_dotenv

# Cargar variables desde el archivo .env si existe (entorno local)
load_dotenv()


def _clave(nombre):
    """Clave del entorno o, si falta, una generada una sola vez y guardada en instance/ (compartida
    entre workers de gunicorn y estable entre reinicios; nunca se versiona)."""
    valor = os.environ.get(nombre)
    if valor:
        return valor
    carpeta = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'instance')
    ruta = os.path.join(carpeta, f'.{nombre.lower()}')
    try:
        os.makedirs(carpeta, exist_ok=True)
        if os.path.exists(ruta):
            with open(ruta, encoding='utf-8') as f:
                existente = f.read().strip()
            if existente:
                return existente
        nuevo = secrets.token_hex(32)
        with open(ruta, 'w', encoding='utf-8') as f:
            f.write(nuevo)
        os.chmod(ruta, 0o600)
        return nuevo
    except OSError:
        return secrets.token_hex(32)


def _bool(nombre, defecto='False'):
    return os.environ.get(nombre, defecto).strip().lower() in ('true', '1', 't', 'yes', 'si')


class Config:
    """Configuración general de la aplicación."""
    DEBUG = _bool('FLASK_DEBUG', 'False')

    # Claves: del entorno (.env) o generadas aleatoriamente y guardadas en instance/ (no versionado).
    # En producción se recomienda definirlas explícitamente en las variables de entorno.
    SECRET_KEY = _clave('SECRET_KEY')
    QR_HMAC_SECRET = _clave('QR_HMAC_SECRET')

    # Base de datos MySQL / TiDB Cloud. Si faltan, se usa SQLite local automáticamente.
    MYSQL_HOST = os.environ.get('MYSQL_HOST')
    MYSQL_USER = os.environ.get('MYSQL_USER')
    MYSQL_PASSWORD = os.environ.get('MYSQL_PASSWORD')
    MYSQL_DB = os.environ.get('MYSQL_DB')
    MYSQL_PORT = int(os.environ.get('MYSQL_PORT', 4000))

    # Cookies de sesión. SECURE solo si se sirve por HTTPS (en http://localhost rompería el login).
    SESSION_COOKIE_SECURE = _bool('SESSION_COOKIE_SECURE', 'False')
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = 'Lax'
    PERMANENT_SESSION_LIFETIME = 60 * 60 * 8  # 8 horas

    # Detrás de un proxy inverso (Render, Cloudflare Tunnel, nginx) activar para leer la IP real.
    TRUST_PROXY = _bool('TRUST_PROXY', 'False')

    # Seguridad QR
    QR_ROTACION_SEGUNDOS = 30       # El QR cambia cada 30 segundos
    QR_TOLERANCIA_PERIODOS = 1      # Acepta 1 período anterior (ventana efectiva ~60s)

    # Validación de red (False por defecto para permitir datos móviles o enlaces públicos)
    VALIDAR_RED = _bool('VALIDAR_RED', 'False')
    MASCARA_SUBRED = int(os.environ.get('MASCARA_SUBRED', 24))

    # Zona horaria de las sesiones y reportes
    TZ = os.environ.get('APP_TZ', 'America/Bogota')
