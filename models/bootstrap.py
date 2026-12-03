"""
Inicialización automática de la base SQLite local (modo sin servidor externo).

* Crea el esquema a partir de database/schema.sql (traducido de MySQL a SQLite).
* Si la base está vacía y SEED_DEMO != false, carga datos de demostración:
  1 admin, 2 instructores, 1 ficha, 11 aprendices y 8 sesiones históricas con
  patrones de asistencia realistas para que historial, métricas y alertas tengan datos.

Las contraseñas de demostración se generan con werkzeug (nunca hashes pegados a mano).
"""
import os
import random
import sqlite3
from datetime import date, datetime, timedelta

from werkzeug.security import generate_password_hash

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PASSWORD_DEMO = os.environ.get('DEMO_PASSWORD', 'sena2026')


def _crear_esquema(ruta):
    from models.db import traducir_esquema_mysql
    with open(os.path.join(RAIZ, 'database', 'schema.sql'), encoding='utf-8') as f:
        sql = traducir_esquema_mysql(f.read())
    conn = sqlite3.connect(ruta)
    try:
        conn.executescript(sql)
        conn.commit()
    finally:
        conn.close()


def inicializar_sqlite():
    from models.db import ruta_sqlite, ejecutar_consulta
    ruta = ruta_sqlite()
    _crear_esquema(ruta)  # idempotente (CREATE TABLE IF NOT EXISTS)

    hay = ejecutar_consulta("SELECT COUNT(*) AS n FROM usuarios", fetchone=True)['n']
    if hay == 0 and os.environ.get('SEED_DEMO', 'true').lower() not in ('false', '0', 'no'):
        cargar_demo()


def cargar_demo():
    from models.db import ejecutar_consulta
    from models import alerta

    pwd = generate_password_hash(PASSWORD_DEMO)
    centro = 'Centro de la Industria, la Empresa y los Servicios - Neiva'

    def usuario(nombre, doc, rol, estado='activo'):
        return ejecutar_consulta(
            "INSERT INTO usuarios (nombre, documento, password_hash, rol, centro, estado) VALUES (%s,%s,%s,%s,%s,%s)",
            (nombre, doc, pwd, rol, centro, estado), commit=True)

    usuario('Rodrigo Muñoz', '1075000001', 'admin')
    diana = usuario('Diana Rojas', '1075000002', 'instructor')
    usuario('Javier Coronado', '1075000003', 'instructor')
    usuario('Liliana Artunduaga', '1075000004', 'instructor', 'desactivado')

    ficha_id = ejecutar_consulta(
        "INSERT INTO fichas (numero, programa, sede, instructor_id, estado, fecha_apertura) VALUES (%s,%s,%s,%s,'activa',%s)",
        ('2830145', 'Análisis y Desarrollo de Software', 'Neiva', diana, date.today() - timedelta(days=90)), commit=True)

    aprendices = [
        ('Juan Esteban Perdomo', '1075342198'), ('Laura Sofía Trujillo', '1075361027'),
        ('Camilo Andrés Vargas', '1075398204'), ('Valentina Cerquera', '1075401152'),
        ('Sebastián Ortiz Polanía', '1075417765'), ('María Fernanda Guzmán', '1075420981'),
        ('Andrés Felipe Ospina', '1075433410'), ('Natalia Ximena Bermeo', '1075447792'),
        ('Cristian David Muñoz', '1075455310'), ('Ricardo Gómez Salazar', '1075462014'),
        ('Paula Andrea León', '1075479903'),
    ]
    ids = {}
    for nombre, doc in aprendices:
        ids[doc] = usuario(nombre, doc, 'aprendiz')
        ejecutar_consulta("INSERT INTO ficha_aprendiz (ficha_id, aprendiz_id) VALUES (%s,%s)",
                          (ficha_id, ids[doc]), commit=True)

    # --- 8 sesiones históricas (días hábiles hacia atrás, la más antigua primero) ---
    rnd = random.Random(2830145)
    fechas = []
    d = date.today() - timedelta(days=1)
    while len(fechas) < 8:
        if d.weekday() < 5:
            fechas.append(d)
        d -= timedelta(days=1)
    fechas.reverse()

    # Patrón de faltas por aprendiz (índice de sesión 0..7) para generar alertas coherentes
    faltas = {
        '1075455310': {2, 3, 4, 5, 6, 7},   # Cristian: 6 faltas, las últimas 6 seguidas -> riesgo alto
        '1075433410': {1, 4},               # Andrés: 2/8 = 25 % -> riesgo moderado
        '1075447792': {3, 6},               # Natalia: 2/8 = 25 % -> riesgo moderado
        '1075420981': {5},                  # María Fernanda: 1/8 = 12.5 % -> riesgo moderado
    }
    for i, f in enumerate(fechas):
        h_ini = datetime(f.year, f.month, f.day, 7, 0, 0)
        sid = ejecutar_consulta(
            "INSERT INTO sesiones (ficha_id, instructor_id, codigo_actual, codigo_timestamp, ip_instructor, fecha, hora_inicio, hora_fin, estado) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,'cerrada')",
            (ficha_id, diana, 'demo', int(h_ini.timestamp()), '192.168.1.15', f, '07:00:00', '07:45:00'), commit=True)
        for doc, aid in ids.items():
            if i in faltas.get(doc, set()):
                ejecutar_consulta(
                    "INSERT INTO asistencias (sesion_id, aprendiz_id, hora_registro, ip_registro, estado) VALUES (%s,%s,%s,'sistema','ausente')",
                    (sid, aid, '07:45:00'), commit=True)
            else:
                minuto = rnd.randint(1, 25)
                ejecutar_consulta(
                    "INSERT INTO asistencias (sesion_id, aprendiz_id, hora_registro, ip_registro, estado) VALUES (%s,%s,%s,%s,'presente')",
                    (sid, aid, f'07:{minuto:02d}:{rnd.randint(0, 59):02d}', f'192.168.1.{rnd.randint(20, 90)}'), commit=True)

    # Una corrección manual de ejemplo (aparece como 'corregido' en el historial)
    ejecutar_consulta(
        "UPDATE asistencias SET estado='corregido', motivo_correccion=%s "
        "WHERE aprendiz_id=%s AND sesion_id=(SELECT id FROM sesiones ORDER BY id LIMIT 1 OFFSET 1)",
        ('Presentó excusa médica válida', ids['1075433410']), commit=True)

    ejecutar_consulta(
        "INSERT INTO auditoria (usuario_id, ip_origen, accion, resultado, detalle) VALUES (%s,%s,%s,%s,%s)",
        (diana, '192.168.1.15', 'CORRECCION_ASISTENCIA', 'exitoso', 'Ajuste manual por excusa médica (datos de demostración)'),
        commit=True)

    # Alertas generadas por las reglas reales (RN-07), no escritas a mano
    alerta.evaluar_ficha(ficha_id)
