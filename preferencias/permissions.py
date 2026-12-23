from functools import wraps

from django.contrib import messages
from django.http import JsonResponse
from django.shortcuts import redirect

from panel.models import Empresa
from .models import AsignacionRolUsuario, PermisoRolModulo, PermisoRolAccion


INICIO_PERMISSION_MATRIX = {
    'dashboard': ['ver'],
}


SALES_PERMISSION_MATRIX = {
    'clientes': ['ver', 'crear', 'editar', 'agenda_contactos', 'crear_cotizacion'],
    'actividades': ['ver', 'crear', 'editar', 'eliminar', 'aprobar', 'imprimir', 'completar', 'reprogramar', 'cancelar'],
    'cotizaciones': ['ver', 'crear', 'editar', 'eliminar', 'aprobar', 'imprimir'],
    'pedidos': ['ver', 'crear', 'editar', 'imprimir', 'validar_stock', 'revision', 'reservar', 'solicitar', 'generar_solicitud_global', 'registrar_pago', 'PagarParaPedido'],
    'salidas': ['ver', 'crear', 'imprimir', 'aprobar', 'surtir_orden', 'actualizar_entrega'],
    'punto_de_venta': ['ver', 'crear', 'listas', 'desactivar_iva', 'descuento', 'hacer_corte_pos'],
    'cortes_de_caja': ['ver', 'nueva_caja', 'cajas', 'ver_ventas', 'ver_articulos', 'imprimir_articulo', 'hacer_corte'],
    'reportes': ['ver', 'exportar'],
}

COSTING_PERMISSION_MATRIX = {
    'costeos': ['ver', 'crear', 'editar', 'eliminar'],
}

PURCHASES_PERMISSION_MATRIX = {
    'proveedores': ['ver', 'crear', 'editar', 'eliminar'],
    'solicitudes': ['ver', 'crear', 'editar', 'imprimir', 'aprobar', 'rechazar', 'autorizar', 'cancelar', 'montos'],
    'ordenes_compra': ['ver', 'crear', 'editar', 'imprimir', 'registrar_pago', 'consolidar', 'aprobar', 'cancelar', 'CargasXML'],
    'recepciones': ['ver', 'crear', 'imprimir', 'cancelar'],
    'devoluciones': ['ver', 'crear', 'imprimir', 'cancelar'],
}

PRODUCTION_PERMISSION_MATRIX = {
    'tablero_control': ['ver', 'crear', 'imprimir', 'editar', 'iniciar_trabajo', 'cancelar_orden', 'enviar_testeo', 'validar_calidad', 'guardar_avance', 'finalizar_trabajo'],
    'catalogos_test': ['ver', 'crear', 'editar', 'eliminar'],
}

TREASURY_PERMISSION_MATRIX = {
    'ingresos': ['ver', 'cancelar'],
    'egresos': ['ver', 'cancelar'],
    'cajas_bancos': ['ver', 'crear', 'editar'],
}

INVENTORY_PERMISSION_MATRIX = {
    'inventario': ['ver', 'crear', 'receta', 'traslado', 'editar', 'precios', 'existencias', 'recetas', 'eliminar'],
    'salida_por_uso': ['ver', 'crear', 'editar', 'aprobar', 'cancelar'],
    'kardex': ['ver'],
    'toma_inventario': ['ver', 'crear', 'editar', 'capturar'],
    'almacenes': ['ver', 'crear', 'editar'],
    'categorias': ['ver', 'crear', 'editar', 'eliminar'],
    'listas': ['ver', 'crear', 'editar', 'eliminar'],
}

HR_PERMISSION_MATRIX = {
    'empleados': [
        'ver', 'crear', 'editar', 'ver_registro', 'eliminar',
        'tipos_turno', 'ver_asistencias', 'editar_asistencias',
        'eliminar_asistencia', 'exportar_excel_asistencias', 'acuse_stps',
    ],
    'asistencias': [
        'ver', 'editar', 'ver_historial', 'eliminar', 'exportador_asistencias', 'acuse_stps',
    ],
    'ausencias': [
        'ver', 'crear', 'editar', 'eliminar', 'exportador', 'aprobar', 'rechazar',
    ],
    'dashboard_asistencias': [
        'ver', 'imprimir',
    ],
    'checador': [
        'ver', 'registrar_rostro',
    ],
    'contratos': ['ver', 'crear', 'editar', 'eliminar', 'importador'],
    'contratistas': ['ver', 'crear', 'editar', 'eliminar', 'importador', 'reporte_contratos', 'reporte_informacion', 'reporte_trabajadores', 'reporte_carga_trabajadores'],
    'beneficiarios': ['ver', 'crear', 'editar', 'eliminar', 'documentacion', 'documentacion_subir', 'documentacion_eliminar', 'documentacion_descargar', 'documentacion_aprobar', 'documentacion_rechazar'],
    'proveedores_contratistas': ['ver', 'crear', 'editar', 'eliminar', 'documentacion', 'documentacion_aprobar', 'documentacion_rechazar', 'documentacion_descargar'],
    'sua': ['ver', 'sua_bim', 'sua_men', 'eliminar', 'alta_empleados', 'asignacion_masiva', 'exportar_excel'],
    'nomina': ['ver', 'crear', 'editar', 'eliminar', 'importador', 'exportador', 'xml_sat'],
}

CENTROS_COSTOS_PERMISSION_MATRIX = {
    'centros_costos': ['ver', 'crear', 'editar', 'eliminar', 'ver_movimientos', 'autorizar_sobregiro', 'distribucion', 'cerrar_periodo'],
}


def is_admin_or_superuser(user):
    if not user or not user.is_authenticated:
        return False
    if getattr(user, 'is_superuser', False) or user.username == 'madmin@crossoversuite':
        return True
    u = (user.username or '').lower()
    if u.startswith('sadmin@') or (u.startswith('admin@') and getattr(user, 'is_staff', False)):
        return True
    return False


def get_empresa_actual(request):
    if not hasattr(request, 'user') or not request.user.is_authenticated:
        return None
    if getattr(request, '_cached_empresa_loaded', False):
        return getattr(request, '_cached_empresa', None)
    empresa = None
    username = getattr(request.user, 'username', '')
    if '@' in username:
        subdominio = username.split('@')[1]
        try:
            empresa = Empresa.objects.get(subdominio=subdominio)
        except Empresa.DoesNotExist:
            empresa = None
    request._cached_empresa = empresa
    request._cached_empresa_loaded = True
    return empresa


def _get_user_asignacion(request, empresa):
    cache_key = (getattr(request.user, 'pk', None), getattr(empresa, 'pk', None))
    if getattr(request, '_cached_rol_asignacion_key', None) == cache_key:
        return getattr(request, '_cached_rol_asignacion', None)
    asignacion = AsignacionRolUsuario.objects.select_related('rol').filter(
        usuario=request.user,
        empresa=empresa
    ).first()
    request._cached_rol_asignacion_key = cache_key
    request._cached_rol_asignacion = asignacion
    return asignacion


def _get_rol_permisos_modulo(request, rol):
    rol_id = getattr(rol, 'pk', None)
    if getattr(request, '_cached_permisos_modulo_rol_id', None) == rol_id:
        return getattr(request, '_cached_permisos_modulo', {})
    permisos = {p.modulo: p for p in PermisoRolModulo.objects.filter(rol=rol)}
    request._cached_permisos_modulo_rol_id = rol_id
    request._cached_permisos_modulo = permisos
    return permisos


def _get_rol_permisos_accion(request, rol):
    rol_id = getattr(rol, 'pk', None)
    if getattr(request, '_cached_permisos_accion_rol_id', None) == rol_id:
        return (
            getattr(request, '_cached_permisos_accion', {}),
            getattr(request, '_cached_areas_con_permisos', set()),
        )
    mapa = {}
    areas = set()
    for area, submodulo, accion, permitido in PermisoRolAccion.objects.filter(rol=rol).values_list(
        'area', 'submodulo', 'accion', 'permitido'
    ):
        mapa[(area, submodulo, accion)] = bool(permitido)
        areas.add(area)
    request._cached_permisos_accion_rol_id = rol_id
    request._cached_permisos_accion = mapa
    request._cached_areas_con_permisos = areas
    return mapa, areas


def user_has_module_permission(request, modulo, accion):
    user = request.user
    if not user.is_authenticated:
        return False

    empresa = get_empresa_actual(request)
    if not empresa:
        return is_admin_or_superuser(user)

    # Verificar si el módulo está habilitado para la empresa
    mapa_modulos = {
        'ventas': 'modulo_ventas',
        'compras': 'modulo_compras',
        'produccion': 'modulo_produccion',
        'inventario': 'modulo_inventarios',
        'tesoreria': 'modulo_tesoreria',
        'recursos_humanos': 'modulo_recursos_humanos',
        'costeos': 'modulo_costeos',
    }
    
    campo_modulo = mapa_modulos.get(modulo)
    if campo_modulo and not getattr(empresa, campo_modulo, True):
        return False

    if is_admin_or_superuser(user):
        return True

    asignacion = _get_user_asignacion(request, empresa)
    if not asignacion:
        return False

    permisos_mod = _get_rol_permisos_modulo(request, asignacion.rol)
    permiso = permisos_mod.get(modulo)
    if not permiso:
        return False

    return bool(getattr(permiso, f'puede_{accion}', False))


def get_sales_permission_matrix(empresa=None):
    if not empresa:
        return SALES_PERMISSION_MATRIX
    has_ventas = getattr(empresa, 'modulo_ventas', True)
    has_pos = getattr(empresa, 'modulo_pos', True)
    if has_ventas and has_pos:
        return SALES_PERMISSION_MATRIX
    elif has_ventas and not has_pos:
        return {k: v for k, v in SALES_PERMISSION_MATRIX.items() if k not in ['punto_de_venta', 'cortes_de_caja']}
    elif not has_ventas and has_pos:
        return {k: v for k, v in SALES_PERMISSION_MATRIX.items() if k in ['punto_de_venta', 'cortes_de_caja']}
    else:
        return {}


def user_has_sales_permission(request, submodulo, accion):
    user = request.user
    if not user.is_authenticated:
        return False

    empresa = get_empresa_actual(request)
    if not empresa:
        return is_admin_or_superuser(user)

    # Verificar si el módulo correspondiente está habilitado para la empresa
    if submodulo in ['punto_de_venta', 'cortes_de_caja']:
        if not getattr(empresa, 'modulo_pos', True):
            return False
    else:
        if not getattr(empresa, 'modulo_ventas', True):
            return False

    if is_admin_or_superuser(user):
        return True

    asignacion = _get_user_asignacion(request, empresa)
    if not asignacion:
        return False

    permisos_accion, _ = _get_rol_permisos_accion(request, asignacion.rol)
    key = ('ventas', submodulo, accion)
    if key in permisos_accion:
        return permisos_accion[key]

    # Fallback para salidas ya existentes en PermisoRolModulo
    if submodulo == 'salidas':
        permiso_modulo = _get_rol_permisos_modulo(request, asignacion.rol).get('ventas')
        if permiso_modulo:
            return bool(getattr(permiso_modulo, f'puede_{accion}', False))

    return False


def require_module_permission(modulo, accion, json_response=False):
    def decorator(view_func):
        @wraps(view_func)
        def wrapped(request, *args, **kwargs):
            if user_has_module_permission(request, modulo, accion):
                return view_func(request, *args, **kwargs)

            if json_response:
                return JsonResponse({'success': False, 'error': 'No cuentas con permiso para esta acción.'}, status=403)

            messages.error(request, 'No cuentas con permiso para esta acción.')
            return redirect('dashboard_inicio')

        return wrapped

    return decorator


def require_sales_permission(submodulo, accion, json_response=False):
    def decorator(view_func):
        @wraps(view_func)
        def wrapped(request, *args, **kwargs):
            if user_has_sales_permission(request, submodulo, accion):
                return view_func(request, *args, **kwargs)

            if json_response:
                return JsonResponse({'success': False, 'error': 'No cuentas con permiso para esta acción.'}, status=403)

            messages.error(request, 'No cuentas con permiso para esta acción.')
            return redirect('dashboard_inicio')

        return wrapped

    return decorator


def user_has_purchase_permission(request, submodulo, accion):
    user = request.user
    if not user.is_authenticated:
        return False

    empresa = get_empresa_actual(request)
    if not empresa:
        return is_admin_or_superuser(user)

    # Verificar si el módulo está habilitado para la empresa
    if not empresa.modulo_compras:
        return False

    if is_admin_or_superuser(user):
        return True

    asignacion = _get_user_asignacion(request, empresa)
    if not asignacion:
        return False

    permisos_accion, _ = _get_rol_permisos_accion(request, asignacion.rol)
    key = ('compras', submodulo, accion)
    if key in permisos_accion:
        return permisos_accion[key]

    # Compatibilidad con roles existentes: si es 'aprobar' o 'rechazar' en solicitudes y aún no se guardó explícitamente,
    # hereda el valor que tenga 'autorizar'
    if submodulo == 'solicitudes' and accion in ['aprobar', 'rechazar']:
        aut_key = ('compras', 'solicitudes', 'autorizar')
        if aut_key in permisos_accion:
            return permisos_accion[aut_key]

    if submodulo == 'devoluciones':
        rec_key = ('compras', 'recepciones', accion)
        if rec_key in permisos_accion:
            return permisos_accion[rec_key]

    return False


def require_purchase_permission(submodulo, accion, json_response=False):
    def decorator(view_func):
        @wraps(view_func)
        def wrapped(request, *args, **kwargs):
            if user_has_purchase_permission(request, submodulo, accion):
                return view_func(request, *args, **kwargs)

            if json_response:
                return JsonResponse({'success': False, 'error': 'No cuentas con permiso para esta acción.'}, status=403)

            messages.error(request, 'No cuentas con permiso para esta acción.')
            return redirect('dashboard_inicio')

        return wrapped

    return decorator


def get_granular_purchase_permissions(request):
    perms = {}
    for submodulo, acciones in PURCHASES_PERMISSION_MATRIX.items():
        perms[submodulo] = {accion: user_has_purchase_permission(request, submodulo, accion) for accion in acciones}
    return perms


def user_has_production_permission(request, submodulo, accion):
    user = request.user
    if not user.is_authenticated:
        return False

    empresa = get_empresa_actual(request)
    if not empresa:
        return is_admin_or_superuser(user)

    # Verificar si el módulo está habilitado para la empresa
    if not empresa.modulo_produccion:
        return False

    if is_admin_or_superuser(user):
        return True

    asignacion = _get_user_asignacion(request, empresa)
    if not asignacion:
        return False

    permisos_accion, _ = _get_rol_permisos_accion(request, asignacion.rol)
    return permisos_accion.get(('produccion', submodulo, accion), False)


def require_production_permission(submodulo, accion, json_response=False):
    def decorator(view_func):
        @wraps(view_func)
        def wrapped(request, *args, **kwargs):
            if user_has_production_permission(request, submodulo, accion):
                return view_func(request, *args, **kwargs)

            if json_response:
                return JsonResponse({'success': False, 'error': 'No cuentas con permiso para esta acción.'}, status=403)

            messages.error(request, 'No cuentas con permiso para esta acción.')
            return redirect('dashboard_inicio')

        return wrapped

    return decorator


def get_granular_production_permissions(request):
    perms = {}
    for submodulo, acciones in PRODUCTION_PERMISSION_MATRIX.items():
        perms[submodulo] = {accion: user_has_production_permission(request, submodulo, accion) for accion in acciones}
    return perms


def user_has_inventory_permission(request, submodulo, accion):
    user = request.user
    if not user.is_authenticated:
        return False

    empresa = get_empresa_actual(request)
    if not empresa:
        return is_admin_or_superuser(user)

    # Verificar si el módulo está habilitado para la empresa
    if not empresa.modulo_inventarios:
        return False

    if is_admin_or_superuser(user):
        return True

    asignacion = _get_user_asignacion(request, empresa)
    if not asignacion:
        return False

    permisos_accion, _ = _get_rol_permisos_accion(request, asignacion.rol)
    return permisos_accion.get(('inventario', submodulo, accion), False)


def require_inventory_permission(submodulo, accion, json_response=False):
    def decorator(view_func):
        @wraps(view_func)
        def wrapped(request, *args, **kwargs):
            if user_has_inventory_permission(request, submodulo, accion):
                return view_func(request, *args, **kwargs)

            if json_response:
                return JsonResponse({'success': False, 'error': 'No cuentas con permiso para esta acción.'}, status=403)

            messages.error(request, 'No cuentas con permiso para esta acción.')
            return redirect('dashboard_inicio')

        return wrapped

    return decorator


def get_granular_inventory_permissions(request):
    perms = {}
    for submodulo, acciones in INVENTORY_PERMISSION_MATRIX.items():
        perms[submodulo] = {accion: user_has_inventory_permission(request, submodulo, accion) for accion in acciones}
    return perms


def get_sales_ui_permissions(request):
    return {
        'clientes': user_has_sales_permission(request, 'clientes', 'ver'),
        'actividades': user_has_sales_permission(request, 'actividades', 'ver'),
        'cotizaciones': user_has_sales_permission(request, 'cotizaciones', 'ver'),
        'pedidos': user_has_sales_permission(request, 'pedidos', 'ver'),
        'salidas': user_has_sales_permission(request, 'salidas', 'ver'),
        'punto_de_venta': user_has_sales_permission(request, 'punto_de_venta', 'ver'),
        'cortes_de_caja': user_has_sales_permission(request, 'cortes_de_caja', 'ver'),
        'reportes': user_has_sales_permission(request, 'reportes', 'ver'),
    }


def get_granular_sales_permissions(request):
    perms = {}
    for submodulo, acciones in SALES_PERMISSION_MATRIX.items():
        perms[submodulo] = {accion: user_has_sales_permission(request, submodulo, accion) for accion in acciones}
    return perms


def user_has_treasury_permission(request, submodulo, accion):
    user = request.user
    if not user.is_authenticated:
        return False

    empresa = get_empresa_actual(request)
    if not empresa:
        return is_admin_or_superuser(user)

    # Verificar si el módulo está habilitado para la empresa
    if not empresa.modulo_tesoreria:
        return False

    if is_admin_or_superuser(user):
        return True

    asignacion = _get_user_asignacion(request, empresa)
    if not asignacion:
        return False
    permisos_accion, _ = _get_rol_permisos_accion(request, asignacion.rol)
    return permisos_accion.get(('tesoreria', submodulo, accion), False)


def require_treasury_permission(submodulo, accion, json_response=False):
    def decorator(view_func):
        @wraps(view_func)
        def wrapped(request, *args, **kwargs):
            if user_has_treasury_permission(request, submodulo, accion):
                return view_func(request, *args, **kwargs)
            if json_response:
                return JsonResponse({'success': False, 'error': 'No cuentas con permiso para esta acción.'}, status=403)
            messages.error(request, 'No cuentas con permiso para esta acción.')
            return redirect('dashboard_inicio')
        return wrapped
    return decorator


def get_granular_treasury_permissions(request):
    perms = {}
    for submodulo, acciones in TREASURY_PERMISSION_MATRIX.items():
        perms[submodulo] = {accion: user_has_treasury_permission(request, submodulo, accion) for accion in acciones}
    return perms


def user_has_hr_permission(request, submodulo, accion):
    user = request.user
    if not user.is_authenticated:
        return False

    empresa = get_empresa_actual(request)
    if not empresa:
        return is_admin_or_superuser(user)

    # Verificar si el módulo está habilitado para la empresa
    if not empresa.modulo_recursos_humanos:
        return False

    if is_admin_or_superuser(user):
        return True

    asignacion = _get_user_asignacion(request, empresa)
    if not asignacion:
        return False

    permisos_accion, areas_con_permisos = _get_rol_permisos_accion(request, asignacion.rol)
    key = ('recursos_humanos', submodulo, accion)
    if key in permisos_accion:
        return permisos_accion[key]

    # Fallback para roles existentes que tenían configurado el permiso legado 'importar'
    if submodulo == 'sua' and accion in ('sua_bim', 'sua_men'):
        imp_key = ('recursos_humanos', 'sua', 'importar')
        if imp_key in permisos_accion:
            return permisos_accion[imp_key]

    # Fallback: si el rol asignado aún no tiene registros de permisos en recursos_humanos
    if 'recursos_humanos' not in areas_con_permisos:
        if accion == 'ver':
            return True

    return False


def require_hr_permission(submodulo, accion, json_response=False):
    def decorator(view_func):
        @wraps(view_func)
        def wrapped(request, *args, **kwargs):
            if user_has_hr_permission(request, submodulo, accion):
                return view_func(request, *args, **kwargs)

            if json_response:
                return JsonResponse({'success': False, 'error': 'No cuentas con permiso para esta acción.'}, status=403)

            messages.error(request, 'No cuentas con permiso para esta acción.')
            return redirect('dashboard_inicio')

        return wrapped

    return decorator


def get_granular_hr_permissions(request):
    perms = {}
    for submodulo, acciones in HR_PERMISSION_MATRIX.items():
        perms[submodulo] = {accion: user_has_hr_permission(request, submodulo, accion) for accion in acciones}
    return perms


def user_has_inicio_permission(request, submodulo, accion):
    user = request.user
    if not user.is_authenticated:
        return False

    empresa = get_empresa_actual(request)
    if not empresa:
        return is_admin_or_superuser(user)

    if is_admin_or_superuser(user):
        return True

    asignacion = _get_user_asignacion(request, empresa)
    if not asignacion:
        return False

    permisos_accion, _ = _get_rol_permisos_accion(request, asignacion.rol)
    return permisos_accion.get(('inicio', submodulo, accion), False)


def require_inicio_permission(submodulo, accion, json_response=False):
    def decorator(view_func):
        @wraps(view_func)
        def wrapped(request, *args, **kwargs):
            if user_has_inicio_permission(request, submodulo, accion):
                return view_func(request, *args, **kwargs)

            if json_response:
                return JsonResponse({'success': False, 'error': 'No cuentas con permiso para esta acción.'}, status=403)

            # Redirigir dinámicamente al primer módulo permitido
            target_url = obtener_url_redireccion_segun_permisos(request)
            if target_url:
                return redirect(target_url)

            messages.error(request, 'No cuentas con permiso para acceder al Inicio.')
            return redirect('login')

        return wrapped

    return decorator


def get_granular_inicio_permissions(request):
    perms = {}
    for submodulo, acciones in INICIO_PERMISSION_MATRIX.items():
        perms[submodulo] = {accion: user_has_inicio_permission(request, submodulo, accion) for accion in acciones}
    return perms


def user_has_centros_costos_permission(request, submodulo, accion):
    user = request.user
    if not user.is_authenticated:
        return False

    empresa = get_empresa_actual(request)
    if not empresa:
        return is_admin_or_superuser(user)

    # Verificar si el módulo está habilitado para la empresa
    if not getattr(empresa, 'modulo_centros_costos', True):
        return False

    if is_admin_or_superuser(user):
        return True

    asignacion = _get_user_asignacion(request, empresa)
    if not asignacion:
        return False

    permisos_accion, _ = _get_rol_permisos_accion(request, asignacion.rol)
    return permisos_accion.get(('centros_costos', submodulo, accion), False)


def require_centros_costos_permission(submodulo, accion, json_response=False):
    def decorator(view_func):
        @wraps(view_func)
        def wrapped(request, *args, **kwargs):
            if user_has_centros_costos_permission(request, submodulo, accion):
                return view_func(request, *args, **kwargs)

            if json_response:
                return JsonResponse({'success': False, 'error': 'No cuentas con permiso para esta acción.'}, status=403)

            messages.error(request, 'No cuentas con permiso para acceder a Centros de Costos.')
            return redirect('dashboard_inicio')

        return wrapped

    return decorator


def get_granular_centros_costos_permissions(request):
    perms = {}
    for submodulo, acciones in CENTROS_COSTOS_PERMISSION_MATRIX.items():
        perms[submodulo] = {accion: user_has_centros_costos_permission(request, submodulo, accion) for accion in acciones}
    return perms


def obtener_url_redireccion_segun_permisos(request):
    # 1. Ventas
    if user_has_sales_permission(request, 'clientes', 'ver'):
        return '/clientes/'
    if user_has_sales_permission(request, 'actividades', 'ver'):
        return '/actividades/'
    if user_has_sales_permission(request, 'cotizaciones', 'ver'):
        return '/cotizaciones/'
    if user_has_sales_permission(request, 'pedidos', 'ver'):
        return '/pedidos/'
    if user_has_sales_permission(request, 'salidas', 'ver'):
        return '/ventas/'
    if user_has_sales_permission(request, 'punto_de_venta', 'ver'):
        return '/ventas/pos/'
    if user_has_sales_permission(request, 'cortes_de_caja', 'ver'):
        return '/ventas/cortes-caja/'

    # 2. Compras
    if user_has_purchase_permission(request, 'proveedores', 'ver'):
        return '/proveedores/'
    if user_has_purchase_permission(request, 'solicitudes', 'ver'):
        return '/solicitudes-compras/'
    if user_has_purchase_permission(request, 'ordenes_compra', 'ver'):
        return '/compras/'
    if user_has_purchase_permission(request, 'recepciones', 'ver'):
        return '/recepciones/'

    # 3. Tesorería
    if user_has_treasury_permission(request, 'ingresos', 'ver'):
        return '/tesoreria/ingresos/'
    if user_has_treasury_permission(request, 'egresos', 'ver'):
        return '/tesoreria/egresos/'
    if user_has_treasury_permission(request, 'cajas_bancos', 'ver'):
        return '/tesoreria/cajas-bancos/'

    # 4. Producción
    if user_has_production_permission(request, 'tablero_control', 'ver'):
        return '/produccion/'
    if user_has_production_permission(request, 'catalogos_test', 'ver'):
        return '/produccion/tests/'

    # 5. Inventario
    if user_has_inventory_permission(request, 'inventario', 'ver'):
        return '/inventario/'
    if user_has_inventory_permission(request, 'kardex', 'ver'):
        return '/inventario/kardex/'
    if user_has_inventory_permission(request, 'almacenes', 'ver'):
        return '/inventario/almacenes/'
    if user_has_inventory_permission(request, 'categorias', 'ver'):
        return '/inventario/categorias/'
    if user_has_inventory_permission(request, 'listas', 'ver'):
        return '/inventario/listas/'

    # 6. Recursos Humanos
    if user_has_hr_permission(request, 'empleados', 'ver'):
        return '/recursos-humanos/empleados/'
    if user_has_hr_permission(request, 'contratos', 'ver'):
        return '/recursos-humanos/contratos/'
    if user_has_hr_permission(request, 'contratistas', 'ver'):
        return '/recursos-humanos/contratistas/'
    if user_has_hr_permission(request, 'beneficiarios', 'ver'):
        return '/recursos-humanos/beneficiarios/'
    if user_has_hr_permission(request, 'sua', 'ver'):
        return '/recursos-humanos/sua/'
    if user_has_hr_permission(request, 'nomina', 'ver'):
        return '/recursos-humanos/nomina/'

    # 7. Costeos
    if user_has_module_permission(request, 'costeos', 'ver'):
        return '/costeos/'

    # 8. Centros de Costos
    if user_has_centros_costos_permission(request, 'centros_costos', 'ver'):
        return '/centros-costos/'

    return None
