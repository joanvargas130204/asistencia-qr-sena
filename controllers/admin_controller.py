"""
Controlador de Administración — Gestión de usuarios, fichas, auditoría y configuración.
"""
from flask import Blueprint, request, render_template, redirect, url_for, session, jsonify, flash
from controllers.auth_controller import requiere_rol
from models import usuario, auditoria, ficha
from models.dashboard import obtener_metricas_admin
from models.db import ejecutar_consulta
from controllers.seguridad import hash_password, obtener_ip_real
import re

ROLES = ('admin', 'instructor', 'aprendiz')
ESTADOS_USUARIO = ('activo', 'desactivado')
ESTADOS_FICHA = ('activa', 'suspendida', 'finalizada', 'archivada')
PATRON_DOC = re.compile(r'^\d{5,15}$')
CLAVES_CONFIG = {'qr_rotacion_segundos': (5, 300), 'umbral_alerta_moderada': (1, 100), 'umbral_alerta_alta': (1, 20)}

admin_bp = Blueprint('admin', __name__)


@admin_bp.route('/admin/panel')
@requiere_rol('admin')
def panel():
    """Muestra el panel de administración con pestañas: dashboard, fichas, usuarios, auditoría, configuración."""
    # Filtros de Usuarios
    filtros_usuarios = {}
    if request.args.get('q'):
        filtros_usuarios['q'] = request.args.get('q').strip()
    if request.args.get('rol'):
        filtros_usuarios['rol'] = request.args.get('rol')
    if request.args.get('estado'):
        filtros_usuarios['estado'] = request.args.get('estado')

    # Filtros de Auditoría
    filtros_auditoria = {}
    if request.args.get('aud_q'):
        filtros_auditoria['q'] = request.args.get('aud_q').strip()
    if request.args.get('aud_accion'):
        filtros_auditoria['accion'] = request.args.get('aud_accion')
    if request.args.get('aud_resultado'):
        filtros_auditoria['resultado'] = request.args.get('aud_resultado')
    if request.args.get('aud_fecha_inicio'):
        filtros_auditoria['fecha_inicio'] = request.args.get('aud_fecha_inicio')
    if request.args.get('aud_fecha_fin'):
        filtros_auditoria['fecha_fin'] = request.args.get('aud_fecha_fin')
    if request.args.get('aud_usuario_id'):
        filtros_auditoria['usuario_id'] = request.args.get('aud_usuario_id')

    try:
        aud_pagina = int(request.args.get('aud_pagina', 1))
        if aud_pagina < 1:
            aud_pagina = 1
    except (ValueError, TypeError):
        aud_pagina = 1

    usuarios_lista = usuario.obtener_todos(filtros_usuarios)
    instructores_lista = usuario.obtener_todos({'rol': 'instructor', 'estado': 'activo'})
    logs = auditoria.obtener_log(filtros_auditoria, pagina=aud_pagina, por_pagina=20)
    fichas_lista = ficha.obtener_todas()
    metricas = obtener_metricas_admin()
    
    # Obtener configuración del sistema
    config = ejecutar_consulta("SELECT * FROM configuracion ORDER BY clave ASC", fetchall=True) or []
    
    # Pestaña activa inicial
    tab_activa = request.args.get('tab', 'dashboard')
    
    return render_template('admin/panel.html', 
                           usuarios=usuarios_lista, 
                           instructores=instructores_lista,
                           auditoria_log=logs, 
                           configuracion=config,
                           fichas=fichas_lista,
                           metricas=metricas,
                           tab_activa=tab_activa,
                           filtros_usuarios=filtros_usuarios,
                           filtros_auditoria=filtros_auditoria,
                           aud_pagina=aud_pagina)


@admin_bp.route('/admin/usuarios/crear', methods=['POST'])
@requiere_rol('admin')
def crear_usuario():
    """Crea un nuevo usuario en el sistema con validaciones."""
    nombre = (request.form.get('nombre') or '').strip()[:100]
    documento = (request.form.get('documento') or '').strip()
    password = (request.form.get('password') or '').strip()
    rol = request.form.get('rol', 'instructor')
    centro = (request.form.get('centro') or 'Centro de la Industria, la Empresa y los Servicios - Neiva').strip()[:100]
    estado = request.form.get('estado', 'activo')

    if not nombre or not documento:
        flash('Nombre y documento son obligatorios para crear el usuario.', 'error')
        return redirect(url_for('admin.panel', tab='usuarios'))
    if not PATRON_DOC.match(documento):
        flash('El documento debe contener solo números (5 a 15 dígitos).', 'error')
        return redirect(url_for('admin.panel', tab='usuarios'))
    if rol not in ROLES or estado not in ESTADOS_USUARIO:
        flash('Rol o estado no válido.', 'error')
        return redirect(url_for('admin.panel', tab='usuarios'))
    if len(password) < 8:
        flash('La contraseña es obligatoria y debe tener al menos 8 caracteres.', 'error')
        return redirect(url_for('admin.panel', tab='usuarios'))

    existente = usuario.obtener_por_documento(documento)
    if existente:
        flash(f'Ya existe un usuario registrado con el documento CC {documento}.', 'warning')
        return redirect(url_for('admin.panel', tab='usuarios'))

    pwd_hash = hash_password(password)
    usuario.crear(nombre, documento, pwd_hash, rol, centro, estado)
    
    ip = obtener_ip_real(request)
    auditoria.registrar(session['user_id'], ip, 'USUARIO_CREADO', 'exitoso', f'{nombre} ({documento}) — Rol: {rol}')
    
    flash(f'Usuario {nombre} (CC {documento}) creado exitosamente.', 'success')
    return redirect(url_for('admin.panel', tab='usuarios'))


@admin_bp.route('/admin/usuarios/editar/<int:id>', methods=['POST'])
@requiere_rol('admin')
def editar_usuario(id):
    """Edita los datos de un usuario existente, incluyendo reseteo de contraseña."""
    nombre = (request.form.get('nombre') or '').strip()
    documento = (request.form.get('documento') or '').strip()
    rol = request.form.get('rol')
    centro = (request.form.get('centro') or '').strip()
    estado = request.form.get('estado')
    password_nuevo = (request.form.get('password') or '').strip()
    
    objetivo = usuario.obtener_por_id(id)
    if not objetivo:
        flash('Usuario no encontrado.', 'error')
        return redirect(url_for('admin.panel', tab='usuarios'))

    datos = {}
    if nombre:
        datos['nombre'] = nombre[:100]
    if documento and documento != objetivo['documento']:
        if not PATRON_DOC.match(documento):
            flash('El documento debe contener solo números (5 a 15 dígitos).', 'error')
            return redirect(url_for('admin.panel', tab='usuarios'))
        if usuario.obtener_por_documento(documento):
            flash(f'Ya existe otro usuario con el documento {documento}.', 'warning')
            return redirect(url_for('admin.panel', tab='usuarios'))
        datos['documento'] = documento
    if rol:
        if rol not in ROLES:
            flash('Rol no válido.', 'error')
            return redirect(url_for('admin.panel', tab='usuarios'))
        datos['rol'] = rol
    if centro:
        datos['centro'] = centro[:100]
    if estado:
        if estado not in ESTADOS_USUARIO:
            flash('Estado no válido.', 'error')
            return redirect(url_for('admin.panel', tab='usuarios'))
        datos['estado'] = estado
    if password_nuevo:
        if len(password_nuevo) < 8:
            flash('La nueva contraseña debe tener al menos 8 caracteres.', 'error')
            return redirect(url_for('admin.panel', tab='usuarios'))
        datos['password'] = password_nuevo

    # Un administrador no puede quitarse a sí mismo el acceso (evita dejar el sistema sin admin)
    if id == session['user_id'] and (datos.get('rol', 'admin') != 'admin' or datos.get('estado', 'activo') != 'activo'):
        flash('No puedes cambiar tu propio rol ni desactivar tu propia cuenta.', 'error')
        return redirect(url_for('admin.panel', tab='usuarios'))

    if datos:
        usuario.actualizar(id, datos)
        detalle = f'Usuario ID {id} actualizado ({", ".join(k for k in datos if k != "password")}{", contraseña" if "password" in datos else ""}).'
        auditoria.registrar(session['user_id'], obtener_ip_real(request), 'USUARIO_EDITADO', 'exitoso', detalle)
        flash('Usuario actualizado correctamente.', 'success')

    return redirect(url_for('admin.panel', tab='usuarios'))


@admin_bp.route('/admin/auditoria')
@requiere_rol('admin')
def api_auditoria():
    """API: Retorna el log de auditoría filtrado en formato JSON."""
    filtros = {}
    if request.args.get('usuario_id'):
        filtros['usuario_id'] = request.args.get('usuario_id')
    if request.args.get('accion'):
        filtros['accion'] = request.args.get('accion')
    if request.args.get('resultado'):
        filtros['resultado'] = request.args.get('resultado')
    if request.args.get('fecha_inicio'):
        filtros['fecha_inicio'] = request.args.get('fecha_inicio')
    if request.args.get('fecha_fin'):
        filtros['fecha_fin'] = request.args.get('fecha_fin')
    
    logs = auditoria.obtener_log(filtros)
    return jsonify(logs)


@admin_bp.route('/admin/config/guardar', methods=['POST'])
@requiere_rol('admin')
def guardar_config():
    """Guarda la configuración del sistema."""
    cambios = []
    for clave, (minimo, maximo) in CLAVES_CONFIG.items():
        valor = (request.form.get(clave) or '').strip()
        if valor == '':
            continue
        if not valor.isdigit() or not (minimo <= int(valor) <= maximo):
            flash(f'Valor no válido para "{clave}": debe ser un número entre {minimo} y {maximo}.', 'error')
            return redirect(url_for('admin.panel', tab='config'))
        ejecutar_consulta("UPDATE configuracion SET valor = %s WHERE clave = %s", (valor, clave), commit=True)
        cambios.append(f'{clave}={valor}')

    ip = obtener_ip_real(request)
    auditoria.registrar(session['user_id'], ip, 'CONFIG_ACTUALIZADA', 'exitoso', 'Parámetros modificados: ' + (', '.join(cambios) or 'sin cambios'))
    
    flash('Configuración guardada correctamente.', 'success')
    return redirect(url_for('admin.panel', tab='config'))


# ============================================================
#  GESTIÓN DE FICHAS (ADMIN)
# ============================================================

@admin_bp.route('/admin/fichas/crear', methods=['POST'])
@requiere_rol('admin')
def crear_ficha():
    """Crea una nueva ficha de caracterización institucional."""
    numero = (request.form.get('numero') or '').strip()
    programa = (request.form.get('programa') or '').strip()
    sede = (request.form.get('sede') or 'Sede Principal - Neiva').strip()
    instructor_id = request.form.get('instructor_id')
    
    if not numero or not programa or not instructor_id:
        flash('Número de ficha, programa e instructor responsable son obligatorios.', 'error')
        return redirect(url_for('admin.panel', tab='fichas'))
        
    instructor = usuario.obtener_por_id(instructor_id) if (instructor_id or '').isdigit() else None
    if not instructor or instructor['rol'] != 'instructor' or instructor['estado'] != 'activo':
        flash('El responsable debe ser un instructor activo.', 'error')
        return redirect(url_for('admin.panel', tab='fichas'))
    if not numero.isdigit():
        flash('El número de ficha debe contener solo dígitos.', 'error')
        return redirect(url_for('admin.panel', tab='fichas'))

    try:
        ficha.crear(numero[:20], programa[:150], sede[:100], instructor['id'])
        ip = obtener_ip_real(request)
        auditoria.registrar(session['user_id'], ip, 'FICHA_CREADA', 'exitoso', f'Ficha {numero} — {programa}')
        flash(f'Ficha {numero} creada exitosamente.', 'success')
    except Exception as e:
        app_log = __import__('logging').getLogger(__name__); app_log.warning('crear_ficha: %s', e)
        flash(f'No se pudo crear la ficha (¿ya existe el número {numero}?).', 'error')
        
    return redirect(url_for('admin.panel', tab='fichas'))


@admin_bp.route('/admin/fichas/estado', methods=['POST'])
@requiere_rol('admin')
def cambiar_estado_ficha():
    """Cambia el estado operativo de una ficha."""
    ficha_id = request.form.get('ficha_id')
    nuevo_estado = request.form.get('estado')
    
    if not (ficha_id or '').isdigit() or nuevo_estado not in ESTADOS_FICHA or not ficha.obtener_por_id(ficha_id):
        flash('Ficha o estado no válido.', 'error')
        return redirect(url_for('admin.panel', tab='fichas'))
        
    datos = {'estado': nuevo_estado}
    if nuevo_estado in ['finalizada', 'archivada']:
        from datetime import date
        datos['fecha_cierre'] = date.today()
        
    ficha.actualizar(ficha_id, datos)
    
    ip = obtener_ip_real(request)
    auditoria.registrar(session['user_id'], ip, 'ESTADO_FICHA_CAMBIADO', 'exitoso', f'Ficha ID {ficha_id} -> {nuevo_estado}')
    flash(f'Estado de la ficha actualizado a "{nuevo_estado}".', 'success')
    return redirect(url_for('admin.panel', tab='fichas'))


