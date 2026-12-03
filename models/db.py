"""
Capa de acceso a datos.

Soporta dos motores con la MISMA interfaz (ejecutar_consulta / ejecutar_transaccion):

  * MySQL / TiDB Cloud  -> cuando están definidas las variables MYSQL_* (producción).
  * SQLite local        -> cuando NO hay variables MYSQL_* (o DB_BACKEND=sqlite).
                           Permite ejecutar el proyecto completo en el navegador sin
                           instalar ni configurar nada (demo, desarrollo y pruebas).

Las consultas se escriben una sola vez con marcadores %s estilo MySQL; para SQLite se
traducen automáticamente (ver _traducir_sql).
"""
import logging
import os
import re
import sqlite3
import threading
from datetime import date, datetime, time as dtime

from config import Config

logger = logging.getLogger(__name__)


class DatabaseConnectionError(Exception):
    """Excepción personalizada para errores de conexión a la base de datos."""
    pass


class IntegrityError(Exception):
    """Violación de integridad (UNIQUE, FK...) independiente del motor."""
    pass


# ---------------------------------------------------------------------------
# Selección de motor
# ---------------------------------------------------------------------------
def usar_sqlite():
    backend = (os.environ.get('DB_BACKEND') or '').strip().lower()
    if backend == 'sqlite':
        return True
    if backend == 'mysql':
        return False
    return not all([Config.MYSQL_HOST, Config.MYSQL_USER, Config.MYSQL_PASSWORD, Config.MYSQL_DB])


def motor():
    return 'sqlite' if usar_sqlite() else 'mysql'


# ---------------------------------------------------------------------------
# SQLite
# ---------------------------------------------------------------------------
_sqlite_lock = threading.Lock()
_sqlite_listo = False


def ruta_sqlite():
    return os.environ.get('SQLITE_PATH') or os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'instance', 'asistencia.sqlite3')


def _traducir_sql(query):
    """Traduce sintaxis MySQL usada por el proyecto a SQLite."""
    q = query.replace('%s', '?')
    q = re.sub(r'INSERT\s+IGNORE\s+INTO', 'INSERT OR IGNORE INTO', q, flags=re.I)
    q = re.sub(r'CURRENT_DATE\s*\(\s*\)', 'CURRENT_DATE', q, flags=re.I)
    q = re.sub(r'\bMONTH\(([^()]+)\)', r"CAST(strftime('%m', \1) AS INTEGER)", q, flags=re.I)
    q = re.sub(r'\bYEAR\(([^()]+)\)', r"CAST(strftime('%Y', \1) AS INTEGER)", q, flags=re.I)
    # CURRENT_DATE de SQLite es UTC; usamos la hora local del proceso (TZ=America/Bogota)
    q = re.sub(r'\bCURRENT_DATE\b', "date('now','localtime')", q, flags=re.I)
    return q


def _adaptar_param(p):
    if isinstance(p, datetime):
        return p.strftime('%Y-%m-%d %H:%M:%S')
    if isinstance(p, date):
        return p.isoformat()
    if isinstance(p, dtime):
        return p.strftime('%H:%M:%S')
    return p


def traducir_esquema_mysql(sql):
    """Convierte database/schema.sql (MySQL) a SQLite."""
    s = re.sub(r'(?im)^\s*CREATE DATABASE[^;]*;\s*', '', sql)
    s = re.sub(r'(?im)^\s*USE\s+[^;]*;\s*', '', s)
    s = re.sub(r'INT\s+AUTO_INCREMENT\s+PRIMARY\s+KEY', 'INTEGER PRIMARY KEY AUTOINCREMENT', s, flags=re.I)
    s = re.sub(r'(\w+)\s+ENUM\(([^)]*)\)', r'\1 TEXT CHECK (\1 IN (\2))', s, flags=re.I)
    s = re.sub(r'TIMESTAMP\s+DEFAULT\s+CURRENT_TIMESTAMP', "TEXT DEFAULT (datetime('now','localtime'))", s, flags=re.I)
    s = re.sub(r'UNIQUE\s+KEY\s+\w+\s*\(', 'UNIQUE (', s, flags=re.I)
    s = re.sub(r'INSERT\s+IGNORE\s+INTO', 'INSERT OR IGNORE INTO', s, flags=re.I)
    return s


def _conectar_sqlite():
    global _sqlite_listo
    ruta = ruta_sqlite()
    if not _sqlite_listo:
        with _sqlite_lock:
            if not _sqlite_listo:
                os.makedirs(os.path.dirname(ruta), exist_ok=True)
                _sqlite_listo = True  # evita recursión: bootstrap usa esta misma capa
                try:
                    from models.bootstrap import inicializar_sqlite
                    inicializar_sqlite()
                except Exception:
                    _sqlite_listo = False
                    raise
    conn = sqlite3.connect(ruta, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA foreign_keys = ON')
    conn.execute('PRAGMA journal_mode = WAL')
    return conn


# ---------------------------------------------------------------------------
# MySQL / TiDB
# ---------------------------------------------------------------------------
_connection_pool = None


def _kwargs_mysql():
    kwargs = {
        'host': Config.MYSQL_HOST,
        'user': Config.MYSQL_USER,
        'password': Config.MYSQL_PASSWORD,
        'database': Config.MYSQL_DB,
        'port': Config.MYSQL_PORT,
    }
    if 'tidbcloud.com' in (Config.MYSQL_HOST or ''):
        import certifi
        kwargs['ssl_verify_cert'] = True
        kwargs['ssl_verify_identity'] = True
        kwargs['ssl_ca'] = certifi.where()
    return kwargs


def _conectar_mysql():
    global _connection_pool
    try:
        import mysql.connector
        from mysql.connector import pooling
    except ImportError as err:
        raise DatabaseConnectionError(
            "Falta el paquete mysql-connector-python (pip install -r requirements.txt)."
        ) from err

    if _connection_pool is None:
        try:
            _connection_pool = pooling.MySQLConnectionPool(
                pool_name="asistencia_pool", pool_size=5, pool_reset_session=True, **_kwargs_mysql())
        except Exception as e:
            logger.warning("No se pudo crear el pool de conexiones: %s. Se usarán conexiones directas.", e)
            _connection_pool = False

    conn = None
    if _connection_pool:
        try:
            conn = _connection_pool.get_connection()
        except Exception:
            conn = None
    if conn is None:
        try:
            conn = mysql.connector.connect(**_kwargs_mysql())
        except mysql.connector.Error as err:
            raise DatabaseConnectionError(
                f"Error conectando a la BD. Código: {err.errno}. Detalle: {err.msg}") from err
    try:
        cur = conn.cursor()
        cur.execute("SET time_zone = '-05:00'")
        cur.close()
    except Exception:
        pass
    return conn


# ---------------------------------------------------------------------------
# API pública
# ---------------------------------------------------------------------------
def obtener_conexion():
    """Retorna una conexión del motor activo."""
    return _conectar_sqlite() if usar_sqlite() else _conectar_mysql()


def _es_integridad(exc):
    if isinstance(exc, sqlite3.IntegrityError):
        return True
    try:
        import mysql.connector
        return isinstance(exc, mysql.connector.IntegrityError)
    except ImportError:
        return False


def ejecutar_consulta(query, params=None, fetchone=False, fetchall=False, commit=False):
    """Ejecuta una consulta SQL y retorna el resultado (dict / lista de dict / lastrowid)."""
    if usar_sqlite():
        conn = _conectar_sqlite()
        try:
            cur = conn.execute(_traducir_sql(query), tuple(_adaptar_param(p) for p in (params or ())))
            if commit:
                conn.commit()
                return cur.lastrowid
            if fetchone:
                fila = cur.fetchone()
                return dict(fila) if fila is not None else None
            if fetchall:
                return [dict(f) for f in cur.fetchall()]
            return None
        except sqlite3.IntegrityError as e:
            conn.rollback()
            raise IntegrityError(str(e)) from e
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    conn = _conectar_mysql()
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute(query, params or ())
        if commit:
            conn.commit()
            return cursor.lastrowid
        if fetchone:
            return cursor.fetchone()
        if fetchall:
            return cursor.fetchall()
        return None
    except Exception as e:
        conn.rollback()
        if _es_integridad(e):
            raise IntegrityError(str(e)) from e
        raise
    finally:
        cursor.close()
        conn.close()


def ejecutar_transaccion(consultas):
    """Ejecuta varias consultas (query, params) en una sola transacción atómica."""
    if usar_sqlite():
        conn = _conectar_sqlite()
        try:
            for query, params in consultas:
                conn.execute(_traducir_sql(query), tuple(_adaptar_param(p) for p in (params or ())))
            conn.commit()
            return True
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    conn = _conectar_mysql()
    cursor = conn.cursor(dictionary=True)
    try:
        for query, params in consultas:
            cursor.execute(query, params or ())
        conn.commit()
        return True
    except Exception:
        conn.rollback()
        raise
    finally:
        cursor.close()
        conn.close()
