from django.shortcuts import render, get_object_or_404, redirect
from django.http import JsonResponse, HttpResponse
from django.contrib.auth.models import User
from django.contrib.auth.decorators import login_required
from django.db import transaction # <--- ESTE FALTABA
from django.utils import timezone
from .models import (
    Moneda, Rol, PermisoRolModulo, AsignacionRolUsuario, PermisoRolAccion,
    Sucursal, AsignacionSucursalUsuario, UsuarioCorreoSMTP, UsuarioTelegram, ConfiguracionEcommerce,
    LogAccion,
)
from .permissions import (
    SALES_PERMISSION_MATRIX,
    PURCHASES_PERMISSION_MATRIX,
    PRODUCTION_PERMISSION_MATRIX,
    INVENTORY_PERMISSION_MATRIX,
    TREASURY_PERMISSION_MATRIX,
    HR_PERMISSION_MATRIX,
    INICIO_PERMISSION_MATRIX,
    CENTROS_COSTOS_PERMISSION_MATRIX,
    get_sales_permission_matrix,
)
from panel.models import Empresa
import csv
import io
import zipfile
from django.apps import apps
from django.db.models import Q
from django.views.decorators.http import require_POST

# Importaciones de modelos para exportación/limpieza
from ventas.models import OrdenVenta, DetalleOrdenVenta, CajaPOS, SesionCajaPOS, CorteZ
from compras.models import OrdenCompra, DetalleCompra
from pedidos.models import Pedido, DetallePedido
from solicitudcompras.models import SolicitudCompra, DetalleSolicitudCompra
from produccion.models import OrdenProduccion, DetalleOrdenProduccion, Test, ItemTest, ResultadoTestOP
from actividades.models import Actividad
from almacenes.models import Almacen, Inventario, Kardex
from core.models import Producto, Categoria as CategoriaCore, Transaccion as TransaccionCore, DetalleReceta
from categorias.models import Categoria, Subcategoria, ListaPrecioCosto
from clientes.models import Cliente, ContactoCliente, Credito
from proveedores.models import Proveedor
from recursos_humanos.models import Empleado, Contrato, Contratista, Beneficiario, ImportacionSUA
from recepciones.models import Recepcion, DetalleRecepcion, DetalleRecepcionExtra
from cotizaciones.models import Cotizacion, DetalleCotizacion
from tesoreria.models import Ingreso, Egreso, PagoPedido, PagoCompra
from decimal import Decimal

# --- HELPER MULTI-TENANCY ---
def get_empresa_actual(request):
    username = request.user.username
    if '@' in username:
        subdominio = username.split('@')[1]
        try:
            return Empresa.objects.get(subdominio=subdominio)
        except Empresa.DoesNotExist:
            return None
    elif request.user.is_authenticated and (request.user.is_superuser or request.user.is_staff):
        return Empresa.objects.filter(activa=True).first()
    return None

# --- VISTA PRINCIPAL (MODIFICADA) ---
@login_required(login_url='/login/')
def dashboard_preferencias(request):
    empresa_actual = get_empresa_actual(request)
    
    # El usuario Master (madmin) puede entrar aquí pero sin empresa asociada
    is_master = (request.user.username == 'madmin@crossoversuite')
    
    if not empresa_actual and not is_master:
        return render(request, 'error_sin_empresa.html', status=403)

    seccion_activa = request.GET.get('section', 'usuarios')
    
    contexto = {
        'seccion': seccion_activa,
        'empresa': empresa_actual,
        'sales_permission_matrix': get_sales_permission_matrix(empresa_actual),
        'purchases_permission_matrix': PURCHASES_PERMISSION_MATRIX,
        'production_permission_matrix': PRODUCTION_PERMISSION_MATRIX,
        'inventory_permission_matrix': INVENTORY_PERMISSION_MATRIX,
        'treasury_permission_matrix': TREASURY_PERMISSION_MATRIX,
        'hr_permission_matrix': HR_PERMISSION_MATRIX,
        'inicio_permission_matrix': INICIO_PERMISSION_MATRIX,
        'centros_costos_permission_matrix': CENTROS_COSTOS_PERMISSION_MATRIX,
    }

    if seccion_activa == 'usuarios':
        # --- REGLA 1 y 3: Filtrar por empresa, ocultar madmin y sadmins ---
        qs = User.objects.exclude(username='madmin@crossoversuite')
        
        # Ocultar todos los sadmin@...
        qs = qs.exclude(username__startswith='sadmin@')
        
        if not is_master:
            # Solo ver usuarios que tengan el prefijo de la empresa (ej: @demo)
            qs = qs.filter(username__contains=f"@{empresa_actual.subdominio}")
            
        tipo_usuario = request.GET.get('tipo', 'administrativos')
        if not getattr(empresa_actual, 'modulo_recursos_humanos', True):
            tipo_usuario = 'administrativos'

        if tipo_usuario == 'beneficiarios':
            qs = qs.filter(beneficiario__isnull=False)
        elif tipo_usuario == 'proveedores':
            qs = qs.filter(proveedor_rh__isnull=False)
        elif tipo_usuario == 'empleados':
            qs = qs.filter(empleado__isnull=False)
        else:
            qs = qs.filter(beneficiario__isnull=True, proveedor_rh__isnull=True, empleado__isnull=True)
            
        contexto['usuarios'] = qs.select_related('empleado', 'beneficiario', 'proveedor_rh', 'config_telegram').order_by('-id')
        contexto['tipo_usuario'] = tipo_usuario
        contexto['roles'] = Rol.objects.filter(empresa=empresa_actual, activo=True).order_by('nombre')
        config_ecom_usr = ConfiguracionEcommerce.objects.filter(empresa=empresa_actual).first() if empresa_actual else None
        contexto['telegram_bot_configurado'] = bool(config_ecom_usr and (config_ecom_usr.telegram_bot_token or '').strip())
        contexto['telegram_bot_username'] = (config_ecom_usr.telegram_bot_username or '').strip() if config_ecom_usr else ''
        if getattr(empresa_actual, 'modulo_recursos_humanos', False):
            contexto['empleados_sin_usuario'] = Empleado.objects.filter(
                empresa=empresa_actual,
                usuario__isnull=True
            ).order_by('nombre', 'apellido_paterno')
    
    elif seccion_activa == 'roles':
        if not request.user.is_staff and not is_master:
            return render(request, 'error_sin_empresa.html', status=403)

        roles = Rol.objects.filter(empresa=empresa_actual).order_by('nombre')
        roles_info = []
        for rol in roles:
            permiso_ventas = PermisoRolModulo.objects.filter(rol=rol, modulo='ventas').first()
            roles_info.append({
                'rol': rol,
                'permiso_ventas': permiso_ventas,
                'total_usuarios': AsignacionRolUsuario.objects.filter(rol=rol).count(),
                'total_permisos_accion': PermisoRolAccion.objects.filter(rol=rol, area='ventas', permitido=True).count()
            })
        contexto['roles_info'] = roles_info

    elif seccion_activa == 'monedas':
        contexto['monedas'] = Moneda.objects.filter(empresa=empresa_actual)
    
    elif seccion_activa == 'sucursales':
        from clientes.models import Cliente
        contexto['sucursales'] = Sucursal.objects.filter(empresa=empresa_actual).order_by('nombre')
        contexto['clientes_activos'] = Cliente.objects.filter(empresa=empresa_actual, estado='activo').order_by('razon_social', 'nombre')
    
    elif seccion_activa == 'obligaciones_patronales':
        if not getattr(empresa_actual, 'modulo_recursos_humanos', True):
            return redirect('dashboard_preferencias')
        from recursos_humanos.models import ConfiguracionJornadaLaboral, DocumentoRequeridoEmpleado
        contexto['documentos_requeridos_empleado'] = DocumentoRequeridoEmpleado.objects.filter(
            empresa=empresa_actual
        ).order_by('orden', 'id')
        contexto['config_jornada'] = ConfiguracionJornadaLaboral.para_empresa(empresa_actual)
        contexto['periodos_acumulacion'] = ConfiguracionJornadaLaboral.PERIODO_ACUMULACION_CHOICES
        contexto['dias_semana_jornada'] = ConfiguracionJornadaLaboral.DIA_INICIO_SEMANA_CHOICES

    elif seccion_activa == 'datos':
        # Solo admin/sadmin pueden entrar aquí
        if not request.user.is_staff:
            return render(request, 'error_sin_empresa.html', status=403)
        if empresa_actual:
            from core.models import Producto
            from clientes.models import Cliente
            from proveedores.models import Proveedor
            from almacenes.models import Almacen, Inventario
            from produccion.models import Test
            from categorias.models import Categoria, Subcategoria, ListaPrecioCosto
            from tesoreria.models import CajaBanco
            from costeos.models import Costeo
            from centros_costos.models import CentroCosto, ClaseCosto, CicloDistribucion
            from recursos_humanos.models import (
                Contratista, Beneficiario, Contrato,
                ProveedorRH, TipoTurno, DocumentoRequeridoEmpleado,
            )

            has_ventas = getattr(empresa_actual, 'modulo_ventas', False)
            has_compras = getattr(empresa_actual, 'modulo_compras', False)
            has_inventarios = getattr(empresa_actual, 'modulo_inventarios', False)
            has_produccion = getattr(empresa_actual, 'modulo_produccion', False)
            has_costeos = getattr(empresa_actual, 'modulo_costeos', False)
            has_centros_costos = getattr(empresa_actual, 'modulo_centros_costos', False)
            has_tesoreria = getattr(empresa_actual, 'modulo_tesoreria', False)
            has_pos = getattr(empresa_actual, 'modulo_pos', False)
            has_rh = getattr(empresa_actual, 'modulo_recursos_humanos', False)

            grupos_catalogo = []

            comercial_items = []
            if has_ventas or has_compras or has_inventarios or has_produccion or has_pos:
                comercial_items.append(('Artículos / Productos', Producto))
            if has_ventas or has_pos:
                comercial_items.append(('Clientes', Cliente))
            if has_compras:
                comercial_items.append(('Proveedores', Proveedor))
            if has_ventas or has_compras or has_inventarios or has_produccion or has_pos:
                comercial_items.extend([
                    ('Categorías', Categoria),
                    ('Subcategorías', Subcategoria),
                    ('Listas de Precios', ListaPrecioCosto),
                ])
            if has_inventarios:
                comercial_items.extend([
                    ('Almacenes', Almacen),
                    ('Inventarios', Inventario),
                ])
            if comercial_items:
                grupos_catalogo.append(('Comercial e Inventarios', 'bi-box-seam', comercial_items))

            prod_costos_items = []
            if has_produccion:
                prod_costos_items.append(('Tests de Producción', Test))
            if has_costeos:
                prod_costos_items.append(('Costeos', Costeo))
            if has_centros_costos:
                prod_costos_items.extend([
                    ('Centros de Costo', CentroCosto),
                    ('Clases de Costo', ClaseCosto),
                    ('Ciclos de Distribución', CicloDistribucion),
                ])
            if prod_costos_items:
                grupos_catalogo.append(('Producción y Costos', 'bi-gear-wide-connected', prod_costos_items))

            tes_pos_items = []
            if has_pos:
                tes_pos_items.append(('Cajas POS', CajaPOS))
            if has_tesoreria:
                tes_pos_items.append(('Cajas y Bancos', CajaBanco))
            if tes_pos_items:
                grupos_catalogo.append(('Tesorería y Punto de Venta', 'bi-cash-stack', tes_pos_items))

            if has_rh:
                grupos_catalogo.append((
                    'Obligaciones Patronales', 'bi-people', [
                        ('Empleados', Empleado),
                        ('Contratistas', Contratista),
                        ('Beneficiarios', Beneficiario),
                        ('Contratos', Contrato),
                        ('Proveedores RH', ProveedorRH),
                        ('Tipos de Turno', TipoTurno),
                        ('Documentos Requeridos', DocumentoRequeridoEmpleado),
                    ]
                ))
            usuarios_qs = User.objects.exclude(
                username='madmin@crossoversuite'
            ).exclude(
                username__startswith='sadmin@'
            ).filter(
                username__contains=f"@{empresa_actual.subdominio}"
            )
            grupos_catalogo.append((
                'Configuración', 'bi-sliders', [
                    ('Usuarios', usuarios_qs),
                    ('Sucursales', Sucursal),
                    ('Monedas', Moneda),
                    ('Roles', Rol),
                ]
            ))

            catalogos_resumen = []
            total_registros_catalogos = 0
            for modulo_nombre, icono, modelos_lista in grupos_catalogo:
                items = []
                subtotal = 0
                for label, source in modelos_lista:
                    if hasattr(source, 'objects'):
                        total = source.objects.filter(empresa=empresa_actual).count()
                    else:
                        total = source.count()
                    items.append({'nombre': label, 'total': total})
                    subtotal += total
                catalogos_resumen.append({
                    'modulo': modulo_nombre,
                    'icono': icono,
                    'subtotal': subtotal,
                    'items': items,
                })
                total_registros_catalogos += subtotal

            contexto['catalogos_resumen'] = catalogos_resumen
            contexto['total_registros_catalogos'] = total_registros_catalogos

    elif seccion_activa == 'log_acciones':
        if not request.user.is_staff and not is_master:
            return render(request, 'error_sin_empresa.html', status=403)
        from django.core.paginator import Paginator
        logs_qs = LogAccion.objects.all()
        if empresa_actual:
            logs_qs = logs_qs.filter(empresa=empresa_actual)

        f_usuario = request.GET.get('usuario', '').strip()
        f_accion = request.GET.get('accion', '').strip()
        f_modulo = request.GET.get('modulo', '').strip()
        f_doc = request.GET.get('q', '').strip()
        f_inicio = request.GET.get('fecha_inicio', '').strip()
        f_fin = request.GET.get('fecha_fin', '').strip()

        if f_usuario:
            logs_qs = logs_qs.filter(usuario_nombre__icontains=f_usuario)
        if f_accion:
            logs_qs = logs_qs.filter(accion=f_accion)
        if f_modulo:
            logs_qs = logs_qs.filter(modulo=f_modulo)
        if f_doc:
            logs_qs = logs_qs.filter(documento__icontains=f_doc)
        if f_inicio:
            logs_qs = logs_qs.filter(fecha__date__gte=f_inicio)
        if f_fin:
            logs_qs = logs_qs.filter(fecha__date__lte=f_fin)

        base_qs = LogAccion.objects.filter(empresa=empresa_actual) if empresa_actual else LogAccion.objects.all()
        contexto['logs_modulos'] = list(base_qs.values_list('modulo', flat=True).distinct().order_by('modulo'))
        contexto['logs_acciones_opts'] = ['Acceso', 'Cierre de sesión', 'Crear', 'Editar', 'Eliminar']
        contexto['logs_filtros'] = {
            'usuario': f_usuario,
            'accion': f_accion,
            'modulo': f_modulo,
            'q': f_doc,
            'fecha_inicio': f_inicio,
            'fecha_fin': f_fin,
        }
        paginator = Paginator(logs_qs.order_by('-fecha'), 50)
        contexto['logs_page'] = paginator.get_page(request.GET.get('page', 1))

    elif seccion_activa == 'ecommerce':
        if not getattr(empresa_actual, 'modulo_ventas', True):
            return redirect('dashboard_preferencias')
        config_ecom, _ = ConfiguracionEcommerce.objects.get_or_create(empresa=empresa_actual)
        contexto['config_ecommerce'] = config_ecom
        ecommerce_url = request.build_absolute_uri(f"/ecommerce/{empresa_actual.subdominio}/")
        contexto['ecommerce_url'] = ecommerce_url

        try:
            import qrcode
            import io
            import base64
            qr = qrcode.QRCode(
                version=1,
                error_correction=qrcode.constants.ERROR_CORRECT_H,
                box_size=8,
                border=2,
            )
            qr.add_data(ecommerce_url)
            qr.make(fit=True)
            img_qr = qr.make_image(fill_color="#0f172a", back_color="#ffffff")
            buf = io.BytesIO()
            img_qr.save(buf, format='PNG')
            qr_b64 = base64.b64encode(buf.getvalue()).decode('utf-8')
            contexto['qr_code_base64'] = f"data:image/png;base64,{qr_b64}"
        except Exception:
            contexto['qr_code_base64'] = ''
            
    return render(request, 'dashboard_preferencias.html', contexto)

# --- VISTA: EXPORTAR DATOS ZIP/CSV ---
def _resolver_ruta_empresa_modelo(model):
    """Encuentra mediante BFS la ruta ORM más corta desde `model` hacia `Empresa`."""
    from collections import deque

    visitados = {model}
    cola = deque([(model, [])])
    while cola:
        actual, ruta = cola.popleft()
        if len(ruta) >= 3:
            continue
        for f in actual._meta.fields:
            if not f.is_relation or not f.related_model:
                continue
            rel_model = f.related_model
            if rel_model is Empresa:
                return '__'.join(ruta + [f.name])
            if rel_model is User or rel_model in visitados:
                continue
            visitados.add(rel_model)
            cola.append((rel_model, ruta + [f.name]))
    return None


_APPS_RESPALDO = {
    'core', 'almacenes', 'categorias', 'clientes', 'proveedores',
    'pedidos', 'ventas', 'compras', 'solicitudcompras', 'cotizaciones',
    'recepciones', 'produccion', 'actividades', 'tesoreria',
    'costeos', 'centros_costos', 'recursos_humanos', 'preferencias',
    'notificaciones',
}
_MODELOS_EXCLUIDOS_RESPALDO = {'FielContratista', 'UsuarioCorreoSMTP', 'UsuarioTelegram'}
_CAMPOS_SENSIBLES_RESPALDO = {'telegram_bot_token', 'password', 'descriptor_facial'}


def _obtener_modelos_respaldo():
    """Retorna modelos elegibles para respaldo multi-empresa ordenados por app y nombre."""
    return sorted(
        (
            m for m in apps.get_models()
            if m._meta.app_label in _APPS_RESPALDO and m.__name__ not in _MODELOS_EXCLUIDOS_RESPALDO
        ),
        key=lambda m: (m._meta.app_label, m.__name__),
    )


def _campos_respaldo_modelo(model):
    """Retorna los campos del modelo excluyendo campos sensibles."""
    return [f for f in model._meta.fields if f.name not in _CAMPOS_SENSIBLES_RESPALDO]


def _sql_literal(val):
    """Formatea un valor de Python/Django como literal SQL seguro."""
    import datetime
    import json
    import math
    import uuid
    from decimal import Decimal

    if val is None:
        return 'NULL'
    if isinstance(val, bool):
        return 'TRUE' if val else 'FALSE'
    if isinstance(val, int):
        return str(val)
    if isinstance(val, float):
        if math.isnan(val) or math.isinf(val):
            return 'NULL'
        return str(val)
    if isinstance(val, Decimal):
        return str(val)
    if isinstance(val, datetime.datetime):
        return "'" + val.strftime('%Y-%m-%d %H:%M:%S.%f%z') + "'"
    if isinstance(val, datetime.date):
        return "'" + val.strftime('%Y-%m-%d') + "'"
    if isinstance(val, datetime.time):
        return "'" + val.strftime('%H:%M:%S.%f') + "'"
    if isinstance(val, (dict, list)):
        text = json.dumps(val, ensure_ascii=False)
    elif isinstance(val, uuid.UUID):
        text = str(val)
    elif isinstance(val, (bytes, bytearray, memoryview)):
        text = bytes(val).hex()
    else:
        text = str(val)
    escaped = text.replace("'", "''")
    return f"'{escaped}'"


@login_required
def exportar_datos_zip(request):
    empresa_actual = get_empresa_actual(request)
    if not empresa_actual or not request.user.is_staff:
        return HttpResponse("Acceso denegado", status=403)

    modelos_ordenados = _obtener_modelos_respaldo()

    buffer = io.BytesIO()
    resumen_rows = []
    with zipfile.ZipFile(buffer, 'w', compression=zipfile.ZIP_DEFLATED) as zip_file:
        for model in modelos_ordenados:
            ruta_empresa = _resolver_ruta_empresa_modelo(model)
            if not ruta_empresa:
                continue

            fields = _campos_respaldo_modelo(model)
            headers = [f.attname for f in fields]

            csv_buffer = io.StringIO()
            writer = csv.writer(csv_buffer)
            writer.writerow(headers)

            count_rows = 0
            try:
                queryset = model.objects.filter(**{ruta_empresa: empresa_actual}).order_by('pk')
                for obj in queryset.iterator(chunk_size=2000):
                    row = []
                    for f in fields:
                        val = getattr(obj, f.attname)
                        row.append('' if val is None else str(val))
                    writer.writerow(row)
                    count_rows += 1
            except Exception as exc:
                writer.writerow([f'ERROR AL EXPORTAR: {exc}'])

            arcname = f"{model._meta.app_label}/{model.__name__}.csv"
            zip_file.writestr(arcname, csv_buffer.getvalue().encode('utf-8-sig'))
            resumen_rows.append([model._meta.app_label, model.__name__, arcname, count_rows])

        resumen_buf = io.StringIO()
        resumen_writer = csv.writer(resumen_buf)
        resumen_writer.writerow(['Modulo', 'Tabla', 'ArchivoCSV', 'Registros'])
        resumen_writer.writerows(resumen_rows)
        zip_file.writestr('RESUMEN_RESPALDO.csv', resumen_buf.getvalue().encode('utf-8-sig'))

    response = HttpResponse(buffer.getvalue(), content_type='application/zip')
    filename = f"Backup_{empresa_actual.subdominio}_{timezone.now().strftime('%Y%m%d_%H%M')}.zip"
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response


@login_required
def exportar_datos_sql(request):
    """Genera un respaldo SQL con sentencias INSERT filtrado por empresa."""
    empresa_actual = get_empresa_actual(request)
    if not empresa_actual or not request.user.is_staff:
        return HttpResponse("Acceso denegado", status=403)

    modelos_ordenados = _obtener_modelos_respaldo()
    now_str = timezone.now().strftime('%Y-%m-%d %H:%M:%S %Z')
    lines = [
        f"-- Respaldo SQL para empresa: {empresa_actual.nombre} ({empresa_actual.subdominio})",
        f"-- Fecha de generacion: {now_str}",
        "BEGIN;",
        "",
    ]

    for model in modelos_ordenados:
        ruta_empresa = _resolver_ruta_empresa_modelo(model)
        if not ruta_empresa:
            continue

        fields = _campos_respaldo_modelo(model)
        if not fields:
            continue

        table_name = model._meta.db_table
        cols_sql = ", ".join(f'"{f.column}"' for f in fields)
        insert_prefix = f'INSERT INTO "{table_name}" ({cols_sql}) VALUES '

        try:
            queryset = model.objects.filter(**{ruta_empresa: empresa_actual}).order_by('pk')
            rows_sql = []
            for obj in queryset.iterator(chunk_size=2000):
                vals = ", ".join(_sql_literal(getattr(obj, f.attname)) for f in fields)
                rows_sql.append(f"{insert_prefix}({vals});")
            if rows_sql:
                lines.append(f"-- Tabla: {table_name} ({model._meta.app_label}.{model.__name__}) - {len(rows_sql)} registros")
                lines.extend(rows_sql)
                lines.append("")
        except Exception as exc:
            lines.append(f"-- ERROR AL EXPORTAR {table_name}: {exc}")
            lines.append("")

    lines.append("COMMIT;")
    sql_content = "\n".join(lines)

    response = HttpResponse(sql_content.encode('utf-8'), content_type='application/sql; charset=utf-8')
    filename = f"Backup_{empresa_actual.subdominio}_{timezone.now().strftime('%Y%m%d_%H%M')}.sql"
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response

def _ejecutar_reinicio_transacciones(empresa_actual, request=None):
    """Elimina todas las transacciones operativas de la empresa en orden de dependencia."""
    from django.db.models import Q
    from core.models import Transaccion as TransaccionCore
    from clientes.models import Credito
    from tesoreria.models import Ingreso, Egreso, PagoPedido, PagoCompra
    from recepciones.models import (
        Recepcion, DetalleRecepcion, DetalleRecepcionExtra,
        DevolucionRecepcion, DetalleDevolucionRecepcion,
    )
    from ventas.models import OrdenVenta, DetalleOrdenVenta, CajaPOS, SesionCajaPOS, CorteZ
    from compras.models import OrdenCompra, DetalleCompra, HistorialOrdenCompra
    from pedidos.models import Pedido, DetallePedido, DocumentoPedido
    from solicitudcompras.models import SolicitudCompra, DetalleSolicitudCompra, HistorialSolicitudCompra
    from produccion.models import OrdenProduccion, DetalleOrdenProduccion, ResultadoTestOP
    from cotizaciones.models import Cotizacion, DetalleCotizacion
    from almacenes.models import (
        Kardex, Inventario, TomaInventario, DetalleTomaInventario,
        SalidaPorUso, DetalleSalidaPorUso,
    )
    from actividades.models import Actividad
    from notificaciones.models import Notificacion
    from recursos_humanos.models import (
        AsistenciaEmpleado, SolicitudCambioAsistencia, AusenciaEmpleado,
        Nomina, ImportacionSUA, SolicitudDescargaSAT,
    )
    from centros_costos.models import (
        DetalleEjecucionCiclo, EjecucionCicloDistribucion, PeriodoContable,
    )

    # 1. Tesorería y Créditos
    Ingreso.objects.filter(empresa=empresa_actual).delete()
    Egreso.objects.filter(empresa=empresa_actual).delete()
    PagoPedido.objects.filter(empresa=empresa_actual).delete()
    PagoCompra.objects.filter(empresa=empresa_actual).delete()
    Credito.objects.filter(empresa=empresa_actual).delete()

    # 2. Detalles y Movimientos de Inventario / Operaciones
    DetalleDevolucionRecepcion.objects.filter(devolucion__empresa=empresa_actual).delete()
    DevolucionRecepcion.objects.filter(empresa=empresa_actual).delete()
    DetalleRecepcionExtra.objects.filter(
        Q(producto__empresa=empresa_actual) | Q(detalle_recepcion__recepcion__empresa=empresa_actual)
    ).delete()
    DetalleRecepcion.objects.filter(recepcion__empresa=empresa_actual).delete()
    DetalleOrdenVenta.objects.filter(orden_venta__empresa=empresa_actual).delete()
    HistorialOrdenCompra.objects.filter(orden_compra__empresa=empresa_actual).delete()
    DetalleCompra.objects.filter(orden_compra__empresa=empresa_actual).delete()
    DocumentoPedido.objects.filter(empresa=empresa_actual).delete()
    DetallePedido.objects.filter(pedido__empresa=empresa_actual).delete()
    HistorialSolicitudCompra.objects.filter(solicitud__empresa=empresa_actual).delete()
    DetalleSolicitudCompra.objects.filter(solicitud__empresa=empresa_actual).delete()
    DetalleOrdenProduccion.objects.filter(orden_produccion__empresa=empresa_actual).delete()
    ResultadoTestOP.objects.filter(orden_produccion__empresa=empresa_actual).delete()
    DetalleCotizacion.objects.filter(cotizacion__empresa=empresa_actual).delete()
    Kardex.objects.filter(empresa=empresa_actual).delete()
    DetalleTomaInventario.objects.filter(toma_inventario__empresa=empresa_actual).delete()
    TomaInventario.objects.filter(empresa=empresa_actual).delete()
    DetalleSalidaPorUso.objects.filter(salida__empresa=empresa_actual).delete()
    SalidaPorUso.objects.filter(empresa=empresa_actual).delete()

    # 3. Cabeceras y Cortes de Caja
    Recepcion.objects.filter(empresa=empresa_actual).delete()
    OrdenCompra.objects.filter(empresa=empresa_actual).delete()
    SolicitudCompra.objects.filter(empresa=empresa_actual).delete()
    OrdenVenta.objects.filter(empresa=empresa_actual).delete()
    OrdenProduccion.objects.filter(empresa=empresa_actual).delete()
    Pedido.objects.filter(empresa=empresa_actual).delete()
    SesionCajaPOS.objects.filter(caja_pos__empresa=empresa_actual).delete()
    CorteZ.objects.filter(empresa=empresa_actual).delete()
    CajaPOS.objects.filter(empresa=empresa_actual).update(estado='cerrada')
    if request is not None and 'sesion_caja_id' in request.session:
        del request.session['sesion_caja_id']
    Cotizacion.objects.filter(empresa=empresa_actual).delete()
    TransaccionCore.objects.filter(empresa=empresa_actual).delete()
    Actividad.objects.filter(empresa=empresa_actual).delete()

    # 4. Transacciones de Recursos Humanos (Asistencias, Ausencias, Nóminas, SUA, SAT)
    SolicitudCambioAsistencia.objects.filter(empresa=empresa_actual).delete()
    AsistenciaEmpleado.objects.filter(empresa=empresa_actual).delete()
    AusenciaEmpleado.objects.filter(empresa=empresa_actual).delete()
    Nomina.objects.filter(empresa=empresa_actual).delete()
    ImportacionSUA.objects.filter(empresa=empresa_actual).delete()
    SolicitudDescargaSAT.objects.filter(empresa=empresa_actual).delete()

    # 5. Transacciones de Centros de Costos y Notificaciones
    DetalleEjecucionCiclo.objects.filter(ejecucion__empresa=empresa_actual).delete()
    EjecucionCicloDistribucion.objects.filter(empresa=empresa_actual).delete()
    PeriodoContable.objects.filter(empresa=empresa_actual).delete()
    Notificacion.objects.filter(empresa=empresa_actual).delete()

    # 6. Resetear stock en inventario
    Inventario.objects.filter(empresa=empresa_actual).update(cantidad=0, reservado=0)


# --- VISTA: REINICIAR TRANSACCIONES (AJAX) ---
@login_required
@transaction.atomic
def reiniciar_transacciones_ajax(request):
    empresa_actual = get_empresa_actual(request)
    if not empresa_actual or not request.user.is_staff:
        return JsonResponse({'success': False, 'error': 'Acceso denegado'})

    if request.method == 'POST':
        try:
            _ejecutar_reinicio_transacciones(empresa_actual, request=request)
            return JsonResponse({'success': True, 'message': 'Transacciones reiniciadas correctamente.'})
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)})
    return JsonResponse({'success': False, 'error': 'Método no permitido'})


# --- VISTA: REINICIAR CATÁLOGOS (AJAX) ---
@login_required
@transaction.atomic
def reiniciar_catalogos_ajax(request):
    empresa_actual = get_empresa_actual(request)
    if not empresa_actual or not request.user.is_staff:
        return JsonResponse({'success': False, 'error': 'Acceso denegado'})

    if request.method == 'POST':
        try:
            from core.models import (
                Producto, DetalleReceta, ModificadorProducto,
                CodigoBarrasAdicional, ConversionUnidad,
            )
            from clientes.models import Cliente
            from proveedores.models import Proveedor, SucursalProveedor, MapeoProductoProveedor
            from almacenes.models import Almacen, Inventario
            from produccion.models import Test
            from categorias.models import Categoria, Subcategoria, ListaPrecioCosto
            from tesoreria.models import CajaBanco
            from ventas.models import CajaPOS
            from costeos.models import Costeo
            from centros_costos.models import (
                SegmentoCicloDistribucion, CicloDistribucion, CentroCosto, ClaseCosto,
            )
            from recursos_humanos.models import (
                Contrato, Empleado, Contratista, Beneficiario, DocumentacionBeneficiario,
                ProveedorRH, DocumentacionProveedor, ExpedienteDigitalEmpleado,
                DocumentoRequeridoEmpleado, VigenciaJornadaLaboral, TipoTurno,
                ConfiguracionJornadaLaboral, FielContratista, ContratistaCorreoSMTP,
                ContratistaRegistroPatronal,
            )

            # 1. Primero transacciones por integridad (PROTECT)
            _ejecutar_reinicio_transacciones(empresa_actual, request=request)

            # 2. Costeos y Centros de Costos
            Costeo.objects.filter(empresa=empresa_actual).delete()
            SegmentoCicloDistribucion.objects.filter(ciclo__empresa=empresa_actual).delete()
            CicloDistribucion.objects.filter(empresa=empresa_actual).delete()
            CentroCosto.objects.filter(empresa=empresa_actual).delete()
            ClaseCosto.objects.filter(empresa=empresa_actual).delete()

            # 3. Productos, Inventario, Clientes y Proveedores
            Inventario.objects.filter(empresa=empresa_actual).delete()
            DetalleReceta.objects.filter(producto_padre__empresa=empresa_actual).delete()
            ModificadorProducto.objects.filter(empresa=empresa_actual).delete()
            CodigoBarrasAdicional.objects.filter(producto__empresa=empresa_actual).delete()
            ConversionUnidad.objects.filter(empresa=empresa_actual).delete()
            MapeoProductoProveedor.objects.filter(empresa=empresa_actual).delete()
            SucursalProveedor.objects.filter(proveedor__empresa=empresa_actual).delete()

            Producto.objects.filter(empresa=empresa_actual).delete()
            Cliente.objects.filter(empresa=empresa_actual).delete()
            Proveedor.objects.filter(empresa=empresa_actual).delete()

            # 4. Recursos Humanos (Catálogos y usuarios exclusivos de empleados)
            ExpedienteDigitalEmpleado.objects.filter(empresa=empresa_actual).delete()
            DocumentoRequeridoEmpleado.objects.filter(empresa=empresa_actual).delete()
            DocumentacionBeneficiario.objects.filter(empresa=empresa_actual).delete()
            DocumentacionProveedor.objects.filter(empresa=empresa_actual).delete()
            Contrato.objects.filter(empresa=empresa_actual).delete()
            emp_user_ids = list(
                Empleado.objects.filter(empresa=empresa_actual, usuario__isnull=False)
                .values_list('usuario_id', flat=True)
            )
            Empleado.objects.filter(empresa=empresa_actual).delete()
            if emp_user_ids:
                User.objects.filter(id__in=emp_user_ids, is_staff=False, is_superuser=False).delete()
            ProveedorRH.objects.filter(empresa=empresa_actual).delete()
            Beneficiario.objects.filter(empresa=empresa_actual).delete()
            FielContratista.objects.filter(contratista__empresa=empresa_actual).delete()
            ContratistaCorreoSMTP.objects.filter(contratista__empresa=empresa_actual).delete()
            ContratistaRegistroPatronal.objects.filter(contratista__empresa=empresa_actual).delete()
            Contratista.objects.filter(empresa=empresa_actual).delete()
            VigenciaJornadaLaboral.objects.filter(empresa=empresa_actual).delete()
            TipoTurno.objects.filter(empresa=empresa_actual).delete()
            ConfiguracionJornadaLaboral.objects.filter(empresa=empresa_actual).delete()

            # 5. Almacenes, Tests, Categorías, Listas y Cajas
            Almacen.objects.filter(empresa=empresa_actual).delete()
            Test.objects.filter(empresa=empresa_actual).delete()
            Categoria.objects.filter(empresa=empresa_actual).delete()
            Subcategoria.objects.filter(empresa=empresa_actual).delete()
            ListaPrecioCosto.objects.filter(empresa=empresa_actual).delete()
            CajaPOS.objects.filter(empresa=empresa_actual).delete()
            CajaBanco.objects.filter(empresa=empresa_actual).delete()

            return JsonResponse({'success': True, 'message': 'Catálogos reiniciados correctamente.'})
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)})
    return JsonResponse({'success': False, 'error': 'Método no permitido'})

# --- API: CREAR MONEDA ---
@login_required
def crear_moneda_ajax(request):
    if request.method == 'POST':
        try:
            empresa_actual = get_empresa_actual(request)
            if not empresa_actual or not request.user.is_staff:
                return JsonResponse({'success': False, 'error': 'Acceso denegado'}, status=403)
            nombre = request.POST.get('nombre')
            siglas = request.POST.get('siglas')
            simbolo = request.POST.get('simbolo')
            factor = request.POST.get('factor', 1.0)

            Moneda.objects.create(
                nombre=nombre,
                siglas=siglas,
                simbolo=simbolo,
                factor=factor,
                responsable=request.user,
                empresa=empresa_actual
            )
            return JsonResponse({'success': True, 'message': 'Moneda registrada correctamente.'})
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)})
    return JsonResponse({'success': False, 'error': 'Método no permitido'})

@login_required
def api_detalle_moneda(request, moneda_id):
    empresa_actual = get_empresa_actual(request)
    moneda = get_object_or_404(Moneda, id=moneda_id, empresa=empresa_actual)
    return JsonResponse({
        'success': True,
        'id': moneda.id,
        'nombre': moneda.nombre,
        'siglas': moneda.siglas,
        'simbolo': moneda.simbolo,
        'factor': str(moneda.factor)
    })

@login_required
def actualizar_moneda_ajax(request, moneda_id):
    if request.method == 'POST':
        try:
            empresa_actual = get_empresa_actual(request)
            if not empresa_actual or not request.user.is_staff:
                return JsonResponse({'success': False, 'error': 'Acceso denegado'}, status=403)
            moneda = get_object_or_404(Moneda, id=moneda_id, empresa=empresa_actual)
            moneda.nombre = request.POST.get('nombre')
            moneda.siglas = request.POST.get('siglas')
            moneda.simbolo = request.POST.get('simbolo')
            moneda.factor = request.POST.get('factor')
            moneda.save()
            return JsonResponse({'success': True, 'message': 'Moneda actualizada correctamente.'})
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)})
    return JsonResponse({'success': False, 'error': 'Método no permitido'})

# --- VISTA: CREAR USUARIO (REGLA 2: PREFIJO AUTOMÁTICO) ---
@login_required(login_url='/login/')
def crear_usuario_ajax(request):
    if request.method == 'POST':
        empresa_actual = get_empresa_actual(request)
        if not empresa_actual or not request.user.is_staff:
            return JsonResponse({'success': False, 'error': 'Acceso denegado.'}, status=403)

        username_corto = (request.POST.get('username') or '').strip()
        email = (request.POST.get('email') or '').strip()
        password = request.POST.get('password1')
        rol = request.POST.get('rol')
        rol_acceso_id = request.POST.get('rol_acceso_id')
        empleado_id = (request.POST.get('empleado_id') or '').strip()

        if not username_corto or not password:
            return JsonResponse({'success': False, 'error': 'El usuario y la contraseña son obligatorios.'})

        empleado_obj = None
        if empleado_id:
            empleado_obj = Empleado.objects.filter(id=empleado_id, empresa=empresa_actual).first()
            if not empleado_obj:
                return JsonResponse({'success': False, 'error': 'El empleado seleccionado no es válido.'})
            if empleado_obj.usuario_id:
                return JsonResponse({'success': False, 'error': 'Este empleado ya tiene un usuario de acceso asignado.'})

        # --- REGLA 2: ASIGNAR PREFIJO AUTOMÁTICO ---
        # Si el usuario puso "juan", se guarda como "juan@demo"
        username_completo = f"{username_corto}@{empresa_actual.subdominio}"

        if User.objects.filter(username=username_completo).exists():
            return JsonResponse({'success': False, 'error': f'El usuario {username_completo} ya existe.'})

        try:
            # Capturar campos SMTP
            smtp_host = (request.POST.get('smtp_host') or '').strip()
            smtp_port_raw = request.POST.get('smtp_port') or '587'
            smtp_user = (request.POST.get('smtp_user') or '').strip()
            smtp_password = request.POST.get('smtp_password') or ''
            use_tls = request.POST.get('use_tls') == 'on' or request.POST.get('use_tls') == 'true'
            use_ssl = request.POST.get('use_ssl') == 'on' or request.POST.get('use_ssl') == 'true'
            if use_ssl:
                use_tls = False
            email_remitente = (request.POST.get('email_remitente') or '').strip()
            nombre_remitente = (request.POST.get('nombre_remitente') or '').strip()
            smtp_port = int(smtp_port_raw) if smtp_port_raw.isdigit() else 587

            with transaction.atomic():
                user = User.objects.create_user(username=username_completo, email=email, password=password)
                
                if empleado_obj:
                    # Usuario exclusivo para portal de empleado (Reloj Checador)
                    user.is_staff = False
                    user.is_superuser = False
                elif rol == 'admin':
                    user.is_staff = True
                    user.is_superuser = True
                else:
                    # Los usuarios con rol 'usuario' no son is_staff para restringir su visibilidad en notificaciones
                    user.is_staff = False
                    user.is_superuser = False 

                user.save()

                if empleado_obj:
                    empleado_obj.usuario = user
                    empleado_obj.save(update_fields=['usuario'])
                elif rol_acceso_id:
                    rol_acceso = Rol.objects.filter(id=rol_acceso_id, empresa=empresa_actual, activo=True).first()
                    if rol_acceso:
                        AsignacionRolUsuario.objects.update_or_create(
                            usuario=user,
                            empresa=empresa_actual,
                            defaults={'rol': rol_acceso}
                        )

                # Guardar configuración SMTP
                if smtp_host or smtp_user:
                    UsuarioCorreoSMTP.objects.create(
                        usuario=user,
                        smtp_host=smtp_host,
                        smtp_port=smtp_port,
                        smtp_user=smtp_user,
                        smtp_password=smtp_password,
                        use_tls=use_tls,
                        use_ssl=use_ssl,
                        email_remitente=email_remitente,
                        nombre_remitente=nombre_remitente
                    )

                # Guardar configuración Telegram
                telegram_chat_id = (request.POST.get('telegram_chat_id') or '').strip()
                telegram_activo = str(request.POST.get('telegram_activo', '')).lower() in ('on', 'true', '1')
                if telegram_chat_id or telegram_activo:
                    UsuarioTelegram.objects.create(
                        usuario=user,
                        chat_id=telegram_chat_id,
                        activo=telegram_activo
                    )
            return JsonResponse({'success': True, 'message': f'Usuario {username_completo} creado correctamente.'})
            
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)})

    return JsonResponse({'success': False, 'error': 'Método no permitido'})

@login_required
def api_detalle_usuario(request, user_id):
    empresa_actual = get_empresa_actual(request)
    if not empresa_actual or not request.user.is_staff:
        return JsonResponse({'error': 'Acceso denegado'}, status=403)
    user = get_object_or_404(User, id=user_id)
    
    if f"@{empresa_actual.subdominio}" not in user.username:
        return JsonResponse({'error': 'Acceso denegado'}, status=403)

    asignacion_rol = AsignacionRolUsuario.objects.filter(usuario=user, empresa=empresa_actual).first()

    smtp_config = getattr(user, 'config_smtp', None)
    smtp_data = {}
    if smtp_config:
        smtp_data = {
            'smtp_host': smtp_config.smtp_host or '',
            'smtp_port': smtp_config.smtp_port or 587,
            'smtp_user': smtp_config.smtp_user or '',
            'smtp_password': smtp_config.smtp_password or '',
            'use_tls': smtp_config.use_tls,
            'use_ssl': smtp_config.use_ssl,
            'email_remitente': smtp_config.email_remitente or '',
            'nombre_remitente': smtp_config.nombre_remitente or '',
        }

    telegram_config = getattr(user, 'config_telegram', None)
    telegram_data = {
        'chat_id': (telegram_config.chat_id or '') if telegram_config else '',
        'activo': bool(telegram_config.activo) if telegram_config else False,
    }

    return JsonResponse({
        'success': True,
        'id': user.id,
        'username_corto': user.username.split('@')[0],
        'email': user.email,
        'is_active': user.is_active,
        'rol': 'admin' if user.is_superuser else 'usuario',
        'rol_acceso_id': asignacion_rol.rol_id if asignacion_rol else '',
        'es_beneficiario': hasattr(user, 'beneficiario'),
        'es_proveedor': hasattr(user, 'proveedor_rh'),
        'es_empleado': hasattr(user, 'empleado'),
        'empleado_id': user.empleado.id if hasattr(user, 'empleado') else '',
        'empleado_nombre': f"{user.empleado.num_empleado} - {user.empleado.nombre} {user.empleado.apellido_paterno}".strip(' -') if hasattr(user, 'empleado') else '',
        'smtp': smtp_data,
        'telegram': telegram_data
    })

@login_required
@transaction.atomic
def actualizar_usuario_ajax(request, user_id):
    if request.method == 'POST':
        try:
            empresa_actual = get_empresa_actual(request)
            if not empresa_actual or not request.user.is_staff:
                return JsonResponse({'success': False, 'error': 'Acceso denegado'}, status=403)
            user = get_object_or_404(User, id=user_id)
            
            if f"@{empresa_actual.subdominio}" not in user.username:
                return JsonResponse({'success': False, 'error': 'Acceso denegado'})

            new_username = request.POST.get('username')
            if new_username:
                username_completo = f"{new_username}@{empresa_actual.subdominio}"
                if username_completo != user.username:
                    if User.objects.filter(username=username_completo).exists():
                        return JsonResponse({'success': False, 'error': 'El nombre de usuario ya está en uso.'})
                    user.username = username_completo

            # Capturar campos SMTP
            smtp_host = (request.POST.get('smtp_host') or '').strip()
            smtp_port_raw = request.POST.get('smtp_port') or '587'
            smtp_user = (request.POST.get('smtp_user') or '').strip()
            smtp_password = request.POST.get('smtp_password') or ''
            use_tls = request.POST.get('use_tls') == 'on' or request.POST.get('use_tls') == 'true'
            use_ssl = request.POST.get('use_ssl') == 'on' or request.POST.get('use_ssl') == 'true'
            if use_ssl:
                use_tls = False
            email_remitente = (request.POST.get('email_remitente') or '').strip()
            nombre_remitente = (request.POST.get('nombre_remitente') or '').strip()
            smtp_port = int(smtp_port_raw) if smtp_port_raw.isdigit() else 587

            user.email = request.POST.get('email')
            if 'is_active' in request.POST:
                user.is_active = request.POST.get('is_active') in ['true', 'on', '1']

            es_portal = hasattr(user, 'beneficiario') or hasattr(user, 'proveedor_rh') or hasattr(user, 'empleado')
            
            if not es_portal:
                rol = request.POST.get('rol')
                rol_acceso_id = request.POST.get('rol_acceso_id')
                if rol == 'admin':
                    user.is_staff = True; user.is_superuser = True
                else:
                    user.is_staff = False; user.is_superuser = False
            
            passw = request.POST.get('password1')
            if passw: user.set_password(passw)
            
            user.save()

            if not es_portal:
                if rol_acceso_id:
                    rol_acceso = Rol.objects.filter(id=rol_acceso_id, empresa=empresa_actual, activo=True).first()
                    if rol_acceso:
                        AsignacionRolUsuario.objects.update_or_create(
                            usuario=user,
                            empresa=empresa_actual,
                            defaults={'rol': rol_acceso}
                        )
                else:
                    AsignacionRolUsuario.objects.filter(usuario=user, empresa=empresa_actual).delete()

            # Guardar/Actualizar configuración SMTP
            if smtp_host or smtp_user:
                smtp_config, created = UsuarioCorreoSMTP.objects.get_or_create(usuario=user)
                smtp_config.smtp_host = smtp_host
                smtp_config.smtp_port = smtp_port
                smtp_config.smtp_user = smtp_user
                if smtp_password:  # Solo actualizar la contraseña si se ingresa una nueva
                    smtp_config.smtp_password = smtp_password
                smtp_config.use_tls = use_tls
                smtp_config.use_ssl = use_ssl
                smtp_config.email_remitente = email_remitente
                smtp_config.nombre_remitente = nombre_remitente
                smtp_config.save()
            else:
                UsuarioCorreoSMTP.objects.filter(usuario=user).delete()

            # Guardar/Actualizar configuración Telegram
            telegram_chat_id = (request.POST.get('telegram_chat_id') or '').strip()
            telegram_activo = str(request.POST.get('telegram_activo', '')).lower() in ('on', 'true', '1')
            if telegram_chat_id or telegram_activo:
                tg_config, _ = UsuarioTelegram.objects.get_or_create(usuario=user)
                tg_config.chat_id = telegram_chat_id
                tg_config.activo = telegram_activo
                tg_config.save()
            else:
                UsuarioTelegram.objects.filter(usuario=user).delete()

            return JsonResponse({'success': True, 'message': 'Usuario actualizado correctamente.'})
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)})
    return JsonResponse({'success': False, 'error': 'Método no permitido'})


@login_required
def crear_rol_ajax(request):
    if request.method != 'POST':
        return JsonResponse({'success': False, 'error': 'Método no permitido'})

    empresa_actual = get_empresa_actual(request)
    if not empresa_actual or not request.user.is_staff:
        return JsonResponse({'success': False, 'error': 'Acceso denegado'}, status=403)

    nombre = (request.POST.get('nombre') or '').strip()
    descripcion = (request.POST.get('descripcion') or '').strip()
    if not nombre:
        return JsonResponse({'success': False, 'error': 'El nombre del rol es obligatorio.'})

    try:
        rol = Rol.objects.create(nombre=nombre, descripcion=descripcion, empresa=empresa_actual, activo=True)
        PermisoRolModulo.objects.create(
            rol=rol,
            modulo='ventas',
            puede_ver=(request.POST.get('ventas_ver') == 'on'),
            puede_crear=(request.POST.get('ventas_crear') == 'on'),
            puede_editar=(request.POST.get('ventas_editar') == 'on'),
            puede_eliminar=(request.POST.get('ventas_eliminar') == 'on'),
            puede_aprobar=(request.POST.get('ventas_aprobar') == 'on'),
            puede_imprimir=(request.POST.get('ventas_imprimir') == 'on')
        )

        for submodulo, acciones in SALES_PERMISSION_MATRIX.items():
            for accion in acciones:
                key = f"perm_ventas__{submodulo}__{accion}"
                PermisoRolAccion.objects.create(
                    rol=rol,
                    area='ventas',
                    submodulo=submodulo,
                    accion=accion,
                    permitido=(request.POST.get(key) == 'on')
                )

        from .permissions import PURCHASES_PERMISSION_MATRIX, PRODUCTION_PERMISSION_MATRIX
        for submodulo, acciones in PURCHASES_PERMISSION_MATRIX.items():
            for accion in acciones:
                key = f"perm_compras__{submodulo}__{accion}"
                PermisoRolAccion.objects.create(
                    rol=rol,
                    area='compras',
                    submodulo=submodulo,
                    accion=accion,
                    permitido=(request.POST.get(key) == 'on')
                )

        for submodulo, acciones in PRODUCTION_PERMISSION_MATRIX.items():
            for accion in acciones:
                key = f"perm_produccion__{submodulo}__{accion}"
                PermisoRolAccion.objects.create(
                    rol=rol,
                    area='produccion',
                    submodulo=submodulo,
                    accion=accion,
                    permitido=(request.POST.get(key) == 'on')
                )

        from .permissions import INVENTORY_PERMISSION_MATRIX
        for submodulo, acciones in INVENTORY_PERMISSION_MATRIX.items():
            for accion in acciones:
                key = f"perm_inventario__{submodulo}__{accion}"
                PermisoRolAccion.objects.create(
                    rol=rol,
                    area='inventario',
                    submodulo=submodulo,
                    accion=accion,
                    permitido=(request.POST.get(key) == 'on')
                )

        from .permissions import TREASURY_PERMISSION_MATRIX, HR_PERMISSION_MATRIX
        for submodulo, acciones in TREASURY_PERMISSION_MATRIX.items():
            for accion in acciones:
                key = f"perm_tesoreria__{submodulo}__{accion}"
                PermisoRolAccion.objects.create(
                    rol=rol,
                    area='tesoreria',
                    submodulo=submodulo,
                    accion=accion,
                    permitido=(request.POST.get(key) == 'on')
                )

        for submodulo, acciones in HR_PERMISSION_MATRIX.items():
            for accion in acciones:
                key = f"perm_recursos_humanos__{submodulo}__{accion}"
                PermisoRolAccion.objects.create(
                    rol=rol,
                    area='recursos_humanos',
                    submodulo=submodulo,
                    accion=accion,
                    permitido=(request.POST.get(key) == 'on')
                )

        for submodulo, acciones in INICIO_PERMISSION_MATRIX.items():
            for accion in acciones:
                key = f"perm_inicio__{submodulo}__{accion}"
                PermisoRolAccion.objects.create(
                    rol=rol,
                    area='inicio',
                    submodulo=submodulo,
                    accion=accion,
                    permitido=(request.POST.get(key) == 'on')
                )

        for submodulo, acciones in CENTROS_COSTOS_PERMISSION_MATRIX.items():
            for accion in acciones:
                key = f"perm_centros_costos__{submodulo}__{accion}"
                PermisoRolAccion.objects.create(
                    rol=rol,
                    area='centros_costos',
                    submodulo=submodulo,
                    accion=accion,
                    permitido=(request.POST.get(key) == 'on')
                )
        return JsonResponse({'success': True, 'message': 'Rol creado correctamente.'})
    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)})


@login_required
def api_detalle_rol(request, rol_id):
    empresa_actual = get_empresa_actual(request)
    if not empresa_actual:
        return JsonResponse({'success': False, 'error': 'Empresa no detectada'}, status=403)

    rol = get_object_or_404(Rol, id=rol_id, empresa=empresa_actual)
    permiso_ventas = PermisoRolModulo.objects.filter(rol=rol, modulo='ventas').first()
    permisos_accion = {}
    permisos_qs = PermisoRolAccion.objects.filter(rol=rol)
    for p in permisos_qs:
        permisos_accion.setdefault(p.area, {}).setdefault(p.submodulo, {})[p.accion] = p.permitido

    # Listado de usuarios asociados a este rol
    usuarios_asignados = AsignacionRolUsuario.objects.filter(rol=rol, empresa=empresa_actual).select_related('usuario')
    usuarios_data = [{
        'id': u.usuario.id,
        'username': u.usuario.username,
        'nombre_completo': f"{u.usuario.first_name} {u.usuario.last_name}".strip() or u.usuario.username,
        'email': u.usuario.email
    } for u in usuarios_asignados]

    # Listado plano de permisos activos (por módulo y acción)
    permisos_activos = []
    
    # 1. Permisos a nivel módulo
    modulos_qs = PermisoRolModulo.objects.filter(rol=rol)
    for m in modulos_qs:
        acciones_modulo = []
        if m.puede_ver: acciones_modulo.append('Ver')
        if m.puede_crear: acciones_modulo.append('Crear')
        if m.puede_editar: acciones_modulo.append('Editar')
        if m.puede_eliminar: acciones_modulo.append('Eliminar')
        if m.puede_aprobar: acciones_modulo.append('Aprobar')
        if m.puede_imprimir: acciones_modulo.append('Imprimir')
        
        if acciones_modulo:
            permisos_activos.append({
                'area': 'Módulo Acceso',
                'submodulo': m.get_modulo_display(),
                'accion': ", ".join(acciones_modulo)
            })

    # 2. Permisos a nivel acción granular
    for p in permisos_qs:
        if p.permitido:
            accion_label = p.accion
            if p.accion == 'PagarParaPedido':
                accion_label = 'PagarParaPedido'
            elif p.accion == 'desactivar_iva':
                accion_label = 'IVA'
            else:
                accion_label = p.accion.replace('_', ' ').title()

            submodulo_label = p.submodulo.replace('_', ' ').title()
            if p.submodulo == 'proveedores_contratistas':
                submodulo_label = 'Proveedores'

            permisos_activos.append({
                'area': p.get_area_display(),
                'submodulo': submodulo_label,
                'accion': accion_label
            })

    return JsonResponse({
        'success': True,
        'id': rol.id,
        'nombre': rol.nombre,
        'descripcion': rol.descripcion or '',
        'activo': rol.activo,
        'ventas': {
            'ver': permiso_ventas.puede_ver if permiso_ventas else False,
            'crear': permiso_ventas.puede_crear if permiso_ventas else False,
            'editar': permiso_ventas.puede_editar if permiso_ventas else False,
            'eliminar': permiso_ventas.puede_eliminar if permiso_ventas else False,
            'aprobar': permiso_ventas.puede_aprobar if permiso_ventas else False,
            'imprimir': permiso_ventas.puede_imprimir if permiso_ventas else False,
        },
        'permisos_accion': permisos_accion,
        'usuarios': usuarios_data,
        'permisos_activos': permisos_activos
    })


@login_required
def actualizar_rol_ajax(request, rol_id):
    if request.method != 'POST':
        return JsonResponse({'success': False, 'error': 'Método no permitido'})

    empresa_actual = get_empresa_actual(request)
    if not empresa_actual or not request.user.is_staff:
        return JsonResponse({'success': False, 'error': 'Acceso denegado'}, status=403)

    rol = get_object_or_404(Rol, id=rol_id, empresa=empresa_actual)
    try:
        rol.nombre = (request.POST.get('nombre') or '').strip()
        rol.descripcion = (request.POST.get('descripcion') or '').strip()
        rol.activo = (request.POST.get('activo') == 'on')
        rol.save()

        permiso_ventas, _ = PermisoRolModulo.objects.get_or_create(rol=rol, modulo='ventas')
        permiso_ventas.puede_ver = (request.POST.get('ventas_ver') == 'on')
        permiso_ventas.puede_crear = (request.POST.get('ventas_crear') == 'on')
        permiso_ventas.puede_editar = (request.POST.get('ventas_editar') == 'on')
        permiso_ventas.puede_eliminar = (request.POST.get('ventas_eliminar') == 'on')
        permiso_ventas.puede_aprobar = (request.POST.get('ventas_aprobar') == 'on')
        permiso_ventas.puede_imprimir = (request.POST.get('ventas_imprimir') == 'on')
        permiso_ventas.save()

        for submodulo, acciones in SALES_PERMISSION_MATRIX.items():
            for accion in acciones:
                key = f"perm_ventas__{submodulo}__{accion}"
                permiso_accion, _ = PermisoRolAccion.objects.get_or_create(
                    rol=rol, area='ventas', submodulo=submodulo, accion=accion
                )
                permiso_accion.permitido = (request.POST.get(key) == 'on')
                permiso_accion.save()

        from .permissions import PURCHASES_PERMISSION_MATRIX, PRODUCTION_PERMISSION_MATRIX
        for submodulo, acciones in PURCHASES_PERMISSION_MATRIX.items():
            for accion in acciones:
                key = f"perm_compras__{submodulo}__{accion}"
                permiso_accion, _ = PermisoRolAccion.objects.get_or_create(
                    rol=rol, area='compras', submodulo=submodulo, accion=accion
                )
                permiso_accion.permitido = (request.POST.get(key) == 'on')
                permiso_accion.save()

        for submodulo, acciones in PRODUCTION_PERMISSION_MATRIX.items():
            for accion in acciones:
                key = f"perm_produccion__{submodulo}__{accion}"
                permiso_accion, _ = PermisoRolAccion.objects.get_or_create(
                    rol=rol, area='produccion', submodulo=submodulo, accion=accion
                )
                permiso_accion.permitido = (request.POST.get(key) == 'on')
                permiso_accion.save()

        from .permissions import INVENTORY_PERMISSION_MATRIX
        for submodulo, acciones in INVENTORY_PERMISSION_MATRIX.items():
            for accion in acciones:
                key = f"perm_inventario__{submodulo}__{accion}"
                permiso_accion, _ = PermisoRolAccion.objects.get_or_create(
                    rol=rol, area='inventario', submodulo=submodulo, accion=accion
                )
                permiso_accion.permitido = (request.POST.get(key) == 'on')
                permiso_accion.save()

        from .permissions import TREASURY_PERMISSION_MATRIX, HR_PERMISSION_MATRIX
        for submodulo, acciones in TREASURY_PERMISSION_MATRIX.items():
            for accion in acciones:
                key = f"perm_tesoreria__{submodulo}__{accion}"
                permiso_accion, _ = PermisoRolAccion.objects.get_or_create(
                    rol=rol, area='tesoreria', submodulo=submodulo, accion=accion
                )
                permiso_accion.permitido = (request.POST.get(key) == 'on')
                permiso_accion.save()

        for submodulo, acciones in HR_PERMISSION_MATRIX.items():
            for accion in acciones:
                key = f"perm_recursos_humanos__{submodulo}__{accion}"
                permiso_accion, _ = PermisoRolAccion.objects.get_or_create(
                    rol=rol, area='recursos_humanos', submodulo=submodulo, accion=accion
                )
                permiso_accion.permitido = (request.POST.get(key) == 'on')
                permiso_accion.save()

        for submodulo, acciones in INICIO_PERMISSION_MATRIX.items():
            for accion in acciones:
                key = f"perm_inicio__{submodulo}__{accion}"
                permiso_accion, _ = PermisoRolAccion.objects.get_or_create(
                    rol=rol, area='inicio', submodulo=submodulo, accion=accion
                )
                permiso_accion.permitido = (request.POST.get(key) == 'on')
                permiso_accion.save()

        for submodulo, acciones in CENTROS_COSTOS_PERMISSION_MATRIX.items():
            for accion in acciones:
                key = f"perm_centros_costos__{submodulo}__{accion}"
                permiso_accion, _ = PermisoRolAccion.objects.get_or_create(
                    rol=rol, area='centros_costos', submodulo=submodulo, accion=accion
                )
                permiso_accion.permitido = (request.POST.get(key) == 'on')
                permiso_accion.save()

        return JsonResponse({'success': True, 'message': 'Rol actualizado correctamente.'})
    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)})


# --- API: SUCURSALES ---
@login_required
def crear_sucursal_ajax(request):
    if request.method == 'POST':
        try:
            empresa_actual = get_empresa_actual(request)
            if not empresa_actual or not request.user.is_staff:
                return JsonResponse({'success': False, 'error': 'Acceso denegado'}, status=403)
            cliente_def_id = request.POST.get('cliente_defecto') or None
            if cliente_def_id:
                cliente_def_obj = Cliente.objects.filter(id=cliente_def_id, empresa=empresa_actual).first()
                cliente_def_id = cliente_def_obj.id if cliente_def_obj else None
            Sucursal.objects.create(
                nombre=request.POST.get('nombre'),
                calle=request.POST.get('calle'),
                numero_exterior=request.POST.get('numero_exterior'),
                numero_interior=request.POST.get('numero_interior'),
                colonia=request.POST.get('colonia'),
                ciudad=request.POST.get('ciudad'),
                estado=request.POST.get('estado'),
                pais=request.POST.get('pais', 'México'),
                cp=request.POST.get('cp'),
                cliente_defecto_id=cliente_def_id,
                empresa=empresa_actual
            )
            return JsonResponse({'success': True, 'message': 'Sucursal registrada correctamente.'})
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)})
    return JsonResponse({'success': False, 'error': 'Método no permitido'})

@login_required
def api_detalle_sucursal(request, sucursal_id):
    empresa_actual = get_empresa_actual(request)
    suc = get_object_or_404(Sucursal, id=sucursal_id, empresa=empresa_actual)
    return JsonResponse({
        'success': True,
        'id': suc.id,
        'nombre': suc.nombre,
        'calle': suc.calle,
        'numero_exterior': suc.numero_exterior,
        'numero_interior': suc.numero_interior or '',
        'colonia': suc.colonia,
        'ciudad': suc.ciudad,
        'estado': suc.estado,
        'pais': suc.pais,
        'cp': suc.cp,
        'cliente_defecto': suc.cliente_defecto_id or ''
    })

@login_required
def actualizar_sucursal_ajax(request, sucursal_id):
    if request.method == 'POST':
        try:
            empresa_actual = get_empresa_actual(request)
            if not empresa_actual or not request.user.is_staff:
                return JsonResponse({'success': False, 'error': 'Acceso denegado'}, status=403)
            suc = get_object_or_404(Sucursal, id=sucursal_id, empresa=empresa_actual)
            cliente_def_id = request.POST.get('cliente_defecto') or None
            if cliente_def_id:
                cliente_def_obj = Cliente.objects.filter(id=cliente_def_id, empresa=empresa_actual).first()
                cliente_def_id = cliente_def_obj.id if cliente_def_obj else None
            suc.nombre = request.POST.get('nombre')
            suc.calle = request.POST.get('calle')
            suc.numero_exterior = request.POST.get('numero_exterior')
            suc.numero_interior = request.POST.get('numero_interior')
            suc.colonia = request.POST.get('colonia')
            suc.ciudad = request.POST.get('ciudad')
            suc.estado = request.POST.get('estado')
            suc.pais = request.POST.get('pais')
            suc.cp = request.POST.get('cp')
            suc.cliente_defecto_id = cliente_def_id
            suc.save()
            return JsonResponse({'success': True, 'message': 'Sucursal actualizada correctamente.'})
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)})
    return JsonResponse({'success': False, 'error': 'Método no permitido'})

@login_required
@require_POST
def cambiar_sucursal_ajax(request):
    empresa_actual = get_empresa_actual(request)
    if not empresa_actual:
        return JsonResponse({'success': False, 'error': 'Empresa no detectada'}, status=403)
    sucursal_id = request.POST.get('sucursal_id')
    if sucursal_id:
        try:
            suc = Sucursal.objects.get(id=int(sucursal_id), empresa=empresa_actual)
        except (ValueError, Sucursal.DoesNotExist):
            return JsonResponse({'success': False, 'error': 'Sucursal no válida para tu empresa.'}, status=403)
        if not request.user.is_superuser:
            asignadas = AsignacionSucursalUsuario.objects.filter(usuario=request.user)
            if asignadas.exists() and not asignadas.filter(sucursal=suc).exists():
                return JsonResponse({'success': False, 'error': 'No tienes permiso para acceder a esta sucursal.'}, status=403)
        request.session['sucursal_id'] = suc.id
        return JsonResponse({'success': True})
    return JsonResponse({'success': False, 'error': 'ID de sucursal no proporcionado'})

@login_required
def eliminar_sucursal_ajax(request, sucursal_id):
    if request.method == 'POST':
        try:
            empresa_actual = get_empresa_actual(request)
            if not empresa_actual or not request.user.is_staff:
                return JsonResponse({'success': False, 'error': 'Acceso denegado'}, status=403)
            suc = get_object_or_404(Sucursal, id=sucursal_id, empresa=empresa_actual)
            suc.delete()
            return JsonResponse({'success': True, 'message': 'Sucursal eliminada correctamente.'})
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)})
    return JsonResponse({'success': False, 'error': 'Método no permitido'})

@login_required
@require_POST
def actualizar_obligaciones_patronales_ajax(request):
    empresa_actual = get_empresa_actual(request)
    if not empresa_actual or not request.user.is_staff or not getattr(empresa_actual, 'modulo_recursos_humanos', True):
        return JsonResponse({'success': False, 'error': 'Acceso denegado'})
    try:
        uma_val = request.POST.get('uma')
        if not uma_val:
            return JsonResponse({'success': False, 'error': 'El valor de la UMA es requerido.'})
        empresa_actual.uma = Decimal(uma_val)
        empresa_actual.save()
        return JsonResponse({'success': True, 'message': 'Obligaciones Patronales actualizadas correctamente.'})
    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)})


def _require_preferencias_rh_admin(request):
    empresa_actual = get_empresa_actual(request)
    if not empresa_actual or not request.user.is_staff or not getattr(empresa_actual, 'modulo_recursos_humanos', True):
        return None
    return empresa_actual


def _parse_bool_flag(val, default=True):
    if val is None:
        return default
    return str(val).strip().lower() in ('1', 'true', 'on', 'si', 'yes')


@login_required
@require_POST
def guardar_doc_requerido_empleado_ajax(request):
    from recursos_humanos.models import DocumentoRequeridoEmpleado
    empresa_actual = _require_preferencias_rh_admin(request)
    if not empresa_actual:
        return JsonResponse({'success': False, 'error': 'Acceso denegado'}, status=403)

    doc_id = (request.POST.get('doc_id') or '').strip()
    nombre = ' '.join((request.POST.get('nombre') or '').split())[:120]
    if not nombre:
        return JsonResponse({'success': False, 'error': 'El nombre del documento es obligatorio.'})

    try:
        orden = max(1, int(request.POST.get('orden') or 1))
    except (ValueError, TypeError):
        orden = 1

    obligatorio = _parse_bool_flag(request.POST.get('obligatorio'), default=True)
    activo = _parse_bool_flag(request.POST.get('activo'), default=True)

    dup_qs = DocumentoRequeridoEmpleado.objects.filter(empresa=empresa_actual, nombre__iexact=nombre)
    if doc_id:
        dup_qs = dup_qs.exclude(id=doc_id)
    if dup_qs.exists():
        return JsonResponse({'success': False, 'error': f'Ya existe un documento llamado "{nombre}".'})

    if doc_id:
        doc = get_object_or_404(DocumentoRequeridoEmpleado, id=doc_id, empresa=empresa_actual)
        doc.nombre = nombre
        doc.obligatorio = obligatorio
        doc.orden = orden
        doc.activo = activo
        doc.save()
        msg = 'Documento actualizado correctamente.'
    else:
        doc = DocumentoRequeridoEmpleado.objects.create(
            empresa=empresa_actual,
            nombre=nombre,
            obligatorio=obligatorio,
            orden=orden,
            activo=activo,
        )
        msg = 'Documento agregado al listado.'

    return JsonResponse({
        'success': True,
        'message': msg,
        'doc': {
            'id': doc.id,
            'nombre': doc.nombre,
            'obligatorio': doc.obligatorio,
            'orden': doc.orden,
            'activo': doc.activo,
        },
    })


@login_required
@require_POST
def eliminar_doc_requerido_empleado_ajax(request, doc_id):
    from recursos_humanos.models import DocumentoRequeridoEmpleado
    empresa_actual = _require_preferencias_rh_admin(request)
    if not empresa_actual:
        return JsonResponse({'success': False, 'error': 'Acceso denegado'}, status=403)

    doc = get_object_or_404(DocumentoRequeridoEmpleado, id=doc_id, empresa=empresa_actual)
    doc.delete()
    return JsonResponse({'success': True, 'message': 'Documento eliminado del listado.'})


@login_required
@require_POST
def cargar_docs_sugeridos_empleado_ajax(request):
    from recursos_humanos.models import DocumentoRequeridoEmpleado
    empresa_actual = _require_preferencias_rh_admin(request)
    if not empresa_actual:
        return JsonResponse({'success': False, 'error': 'Acceso denegado'}, status=403)

    sugeridos = [
        'INE / Identificación Oficial',
        'Acta de Nacimiento',
        'CURP',
        'Comprobante de Domicilio',
        'Constancia de Situación Fiscal',
        'Número de Seguridad Social (NSS)',
    ]
    existentes_lower = {
        n.lower()
        for n in DocumentoRequeridoEmpleado.objects.filter(empresa=empresa_actual).values_list('nombre', flat=True)
    }
    siguiente_orden = (
        DocumentoRequeridoEmpleado.objects.filter(empresa=empresa_actual).count() + 1
    )
    agregados = 0
    for nombre in sugeridos:
        if nombre.lower() in existentes_lower:
            continue
        DocumentoRequeridoEmpleado.objects.create(
            empresa=empresa_actual,
            nombre=nombre,
            obligatorio=True,
            orden=siguiente_orden,
            activo=True,
        )
        siguiente_orden += 1
        agregados += 1

    return JsonResponse({
        'success': True,
        'message': f'Se agregaron {agregados} documentos sugeridos.' if agregados else 'Todos los documentos sugeridos ya están configurados.',
    })


@login_required
@require_POST
def guardar_configuracion_jornada_ajax(request):
    from decimal import InvalidOperation
    from recursos_humanos.models import ConfiguracionJornadaLaboral
    empresa_actual = _require_preferencias_rh_admin(request)
    if not empresa_actual:
        return JsonResponse({'success': False, 'error': 'Acceso denegado'}, status=403)

    def _parse_dec(field, default_val, min_val=Decimal('0')):
        raw = (request.POST.get(field) or '').strip()
        if raw == '':
            return Decimal(str(default_val))
        val = Decimal(raw)
        if val < min_val:
            raise ValueError(f'El campo {field} no puede ser menor a {min_val}.')
        return val.quantize(Decimal('0.01'))

    def _parse_int(field, default_val, min_val=0, max_val=None):
        raw = (request.POST.get(field) or '').strip()
        if raw == '':
            return default_val
        val = int(raw)
        if val < min_val or (max_val is not None and val > max_val):
            raise ValueError(f'Valor fuera de rango para {field}.')
        return val

    try:
        dia_inicio = _parse_int('dia_inicio_semana', 0, min_val=0, max_val=6)
        jornada_diaria = _parse_dec('jornada_total_diaria', '8.00')
        horas_semanales = (jornada_diaria * Decimal('6.00')).quantize(Decimal('0.01'))

        defaults = {
            'horas_ordinarias_semanales': horas_semanales,
            'jornada_total_diaria': jornada_diaria,
            'limite_horas_extras_dobles': _parse_dec('limite_horas_extras_dobles', '9.00'),
            'limite_horas_extras_triples': _parse_dec('limite_horas_extras_triples', '4.00'),
            'multiplicador_horas_dobles': _parse_dec('multiplicador_horas_dobles', '2.00'),
            'multiplicador_horas_triples': _parse_dec('multiplicador_horas_triples', '3.00'),
            'maximo_horas_extras_dia': _parse_dec('maximo_horas_extras_dia', '5.00'),
            'maximo_dias_horas_extras': _parse_int('maximo_dias_horas_extras', 5, min_val=0, max_val=31),
            'periodo_acumulacion': 'semanal',
            'dia_inicio_semana': dia_inicio,
            'minutos_tolerancia': _parse_int('minutos_tolerancia', 10, min_val=0, max_val=180),
        }
    except (InvalidOperation, ValueError, TypeError) as exc:
        return JsonResponse({'success': False, 'error': f'Verifica los valores capturados: {exc}'}, status=400)

    ConfiguracionJornadaLaboral.objects.update_or_create(
        empresa=empresa_actual,
        defaults=defaults,
    )
    return JsonResponse({
        'success': True,
        'message': 'Configuración de jornadas laborales guardada correctamente.',
    })


@login_required
def obtener_sucursales_usuario_json(request, user_id):
    empresa_actual = get_empresa_actual(request)
    if not empresa_actual or not request.user.is_staff:
        return JsonResponse({'success': False, 'error': 'Acceso denegado'})

    user_obj = get_object_or_404(User, id=user_id)
    is_master = (request.user.username == 'madmin@crossoversuite')
    if not is_master and f"@{empresa_actual.subdominio}" not in user_obj.username:
        return JsonResponse({'success': False, 'error': 'El usuario no pertenece a tu empresa'})

    sucursales = Sucursal.objects.filter(empresa=empresa_actual).order_by('nombre')
    asignadas = AsignacionSucursalUsuario.objects.filter(usuario=user_obj)
    asignadas_ids = set(asignadas.values_list('sucursal_id', flat=True))
    predeterminada_id = None
    pred = asignadas.filter(es_predeterminada=True).first()
    if pred:
        predeterminada_id = pred.sucursal_id

    sucursales_data = []
    for s in sucursales:
        sucursales_data.append({
            'id': s.id,
            'nombre': s.nombre,
            'calle': s.calle,
            'ciudad': s.ciudad,
            'asignada': s.id in asignadas_ids,
            'es_predeterminada': s.id == predeterminada_id
        })

    return JsonResponse({
        'success': True,
        'username': user_obj.username,
        'sucursales': sucursales_data
    })


@login_required
@require_POST
@transaction.atomic
def guardar_sucursales_usuario_ajax(request, user_id):
    empresa_actual = get_empresa_actual(request)
    if not empresa_actual or not request.user.is_staff:
        return JsonResponse({'success': False, 'error': 'Acceso denegado'})

    user_obj = get_object_or_404(User, id=user_id)
    is_master = (request.user.username == 'madmin@crossoversuite')
    if not is_master and f"@{empresa_actual.subdominio}" not in user_obj.username:
        return JsonResponse({'success': False, 'error': 'El usuario no pertenece a tu empresa'})

    sucursales_seleccionadas = request.POST.getlist('sucursales')
    predeterminada_id = request.POST.get('predeterminada')

    sucursales_validas = set(Sucursal.objects.filter(empresa=empresa_actual).values_list('id', flat=True))
    
    ids_asignar = []
    for s_id in sucursales_seleccionadas:
        try:
            val_id = int(s_id)
            if val_id in sucursales_validas:
                ids_asignar.append(val_id)
        except ValueError:
            pass

    val_pred_id = None
    if predeterminada_id:
        try:
            val_pred_id = int(predeterminada_id)
            if val_pred_id not in sucursales_validas:
                val_pred_id = None
        except ValueError:
            pass

    if ids_asignar and (not val_pred_id or val_pred_id not in ids_asignar):
        val_pred_id = ids_asignar[0]

    AsignacionSucursalUsuario.objects.filter(usuario=user_obj).delete()

    for s_id in ids_asignar:
        AsignacionSucursalUsuario.objects.create(
            usuario=user_obj,
            sucursal_id=s_id,
            es_predeterminada=(s_id == val_pred_id)
        )

    return JsonResponse({'success': True, 'message': 'Permisos de sucursal guardados correctamente.'})


@login_required
def api_probar_smtp(request):
    if request.method != 'POST':
        return JsonResponse({'success': False, 'error': 'Método no permitido'})

    empresa_actual = get_empresa_actual(request)
    if not empresa_actual or not request.user.is_staff:
        return JsonResponse({'success': False, 'error': 'Acceso denegado'}, status=403)

    smtp_host = (request.POST.get('smtp_host') or '').strip()
    smtp_port_raw = request.POST.get('smtp_port') or '587'
    smtp_user = (request.POST.get('smtp_user') or '').strip()
    smtp_password = request.POST.get('smtp_password') or ''
    use_tls = request.POST.get('use_tls') == 'on' or request.POST.get('use_tls') == 'true'
    use_ssl = request.POST.get('use_ssl') == 'on' or request.POST.get('use_ssl') == 'true'
    if use_ssl:
        use_tls = False
    email_remitente = (request.POST.get('email_remitente') or '').strip() or smtp_user
    nombre_remitente = (request.POST.get('nombre_remitente') or '').strip() or "Sistema de Inventario"

    if not smtp_host or not smtp_user:
        return JsonResponse({'success': False, 'error': 'El Host SMTP y el Usuario SMTP son obligatorios.'})

    # Si la contraseña está vacía y tenemos el ID del usuario, recuperamos la que ya esté guardada en DB
    usuario_id = request.POST.get('usuario_id')
    if not smtp_password and usuario_id:
        try:
            existing = UsuarioCorreoSMTP.objects.select_related('usuario').get(usuario_id=usuario_id)
            if f"@{empresa_actual.subdominio}" in existing.usuario.username:
                smtp_password = existing.smtp_password
        except UsuarioCorreoSMTP.DoesNotExist:
            pass

    if not smtp_password:
        return JsonResponse({'success': False, 'error': 'La contraseña SMTP es obligatoria.'})

    try:
        from django.core.mail.backends.smtp import EmailBackend
        from django.core.mail import EmailMessage

        backend = EmailBackend(
            host=smtp_host,
            port=int(smtp_port_raw) if smtp_port_raw.isdigit() else 587,
            username=smtp_user,
            password=smtp_password,
            use_tls=use_tls,
            use_ssl=use_ssl,
            timeout=10,
            fail_silently=False
        )

        asunto = "Prueba de Configuración SMTP - CrossoverSuite"
        cuerpo = (
            "Estimado usuario:\n\n"
            "La configuración del correo electrónico se ha realizado correctamente. Este mensaje confirma que la conexión SMTP funciona de manera adecuada.\n\n"
            f"Servidor: {smtp_host}\n"
            f"Usuario: {smtp_user}\n\n"
            "Atentamente,\n"
            "Sistema CrossoverSuite"
        )

        # El correo de prueba se envía a la misma cuenta SMTP configurada (auto-envío)
        # para garantizar que el destinatario sea válido y exista.
        destinatario = smtp_user

        email = EmailMessage(
            subject=asunto,
            body=cuerpo,
            from_email=f"{nombre_remitente} <{email_remitente}>",
            to=[destinatario],
            connection=backend
        )
        email.send()
        return JsonResponse({'success': True, 'message': f'Conexión SMTP exitosa. Correo de prueba enviado a {destinatario}.'})
    except Exception as e:
        return JsonResponse({'success': False, 'error': f'Error de conexión SMTP: {str(e)}'})


@login_required
@require_POST
def actualizar_config_ecommerce_ajax(request):
    empresa_actual = get_empresa_actual(request)
    if not empresa_actual or not getattr(empresa_actual, 'modulo_ventas', True):
        return JsonResponse({'success': False, 'error': 'Acceso denegado.'}, status=403)
    
    try:
        config_ecom, _ = ConfiguracionEcommerce.objects.get_or_create(empresa=empresa_actual)
        
        data = request.POST
        if not data and request.body:
            try:
                import json
                data = json.loads(request.body)
            except Exception:
                data = {}

        activo_val = data.get('activo')
        solo_stock_val = data.get('solo_con_stock')

        if activo_val is not None:
            config_ecom.activo = str(activo_val).lower() in ['true', 'on', '1']
        if solo_stock_val is not None:
            solo_con_stock = str(solo_stock_val).lower() in ['true', 'on', '1']
            config_ecom.solo_con_stock = solo_con_stock
            config_ecom.mostrar_solo_con_stock = solo_con_stock

        if 'telegram_bot_token' in data:
            new_token = (data.get('telegram_bot_token') or '').strip()
            prev_token = (config_ecom.telegram_bot_token or '').strip()
            config_ecom.telegram_bot_token = new_token
            if not new_token:
                config_ecom.telegram_bot_username = ''
            elif new_token != prev_token or not config_ecom.telegram_bot_username:
                from .telegram_utils import verificar_bot_telegram
                ok_bot, bot_info, _ = verificar_bot_telegram(new_token)
                if ok_bot and bot_info:
                    config_ecom.telegram_bot_username = bot_info.get('username') or ''
            if 'telegram_bot_username' in data and not config_ecom.telegram_bot_username:
                config_ecom.telegram_bot_username = (data.get('telegram_bot_username') or '').strip().lstrip('@')

        config_ecom.save()
        
        return JsonResponse({
            'success': True,
            'message': 'Configuración de Ecommerce guardada correctamente.',
            'activo': config_ecom.activo,
            'solo_con_stock': config_ecom.solo_con_stock,
            'mostrar_solo_con_stock': config_ecom.mostrar_solo_con_stock,
            'telegram_bot_configurado': bool((config_ecom.telegram_bot_token or '').strip()),
            'telegram_bot_username': config_ecom.telegram_bot_username or ''
        })
    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=500)


@login_required
@require_POST
def api_verificar_bot_telegram(request):
    empresa_actual = get_empresa_actual(request)
    if not empresa_actual or not request.user.is_staff:
        return JsonResponse({'success': False, 'error': 'Acceso denegado.'}, status=403)

    from .telegram_utils import verificar_bot_telegram
    token = (request.POST.get('telegram_bot_token') or '').strip()
    config_ecom, _ = ConfiguracionEcommerce.objects.get_or_create(empresa=empresa_actual)
    if not token:
        token = (config_ecom.telegram_bot_token or '').strip()
    if not token:
        return JsonResponse({'success': False, 'error': 'Ingresa un Bot Token de @BotFather para verificar.'})

    ok, info, err = verificar_bot_telegram(token)
    if not ok:
        return JsonResponse({'success': False, 'error': f'Token inválido o sin conexión con Telegram: {err}'})

    config_ecom.telegram_bot_token = token
    config_ecom.telegram_bot_username = info.get('username') or ''
    config_ecom.save(update_fields=['telegram_bot_token', 'telegram_bot_username'])

    return JsonResponse({
        'success': True,
        'username': info.get('username') or '',
        'first_name': info.get('first_name') or '',
        'message': f"Bot conectado correctamente: @{info.get('username')} ({info.get('first_name')})."
    })


@login_required
@require_POST
def api_detectar_chats_telegram(request):
    empresa_actual = get_empresa_actual(request)
    if not empresa_actual or not request.user.is_staff:
        return JsonResponse({'success': False, 'error': 'Acceso denegado.'}, status=403)

    config_ecom = ConfiguracionEcommerce.objects.filter(empresa=empresa_actual).first()
    token = (config_ecom.telegram_bot_token or '').strip() if config_ecom else ''
    if not token:
        return JsonResponse({
            'success': False,
            'error': 'Primero configura y guarda el Token del Bot de Telegram en Preferencias → E-commerce.'
        })

    from .telegram_utils import obtener_chats_recientes_telegram
    ok, chats, err = obtener_chats_recientes_telegram(token)
    if not ok:
        return JsonResponse({'success': False, 'error': f'No se pudo consultar Telegram: {err}'})

    return JsonResponse({
        'success': True,
        'chats': chats,
        'bot_username': (config_ecom.telegram_bot_username or '') if config_ecom else ''
    })


@login_required
@require_POST
def api_probar_telegram_usuario(request):
    empresa_actual = get_empresa_actual(request)
    if not empresa_actual or not request.user.is_staff:
        return JsonResponse({'success': False, 'error': 'Acceso denegado.'}, status=403)

    chat_id = (request.POST.get('telegram_chat_id') or '').strip()
    if not chat_id:
        return JsonResponse({'success': False, 'error': 'Ingresa el Chat ID de Telegram antes de enviar la prueba.'})

    config_ecom = ConfiguracionEcommerce.objects.filter(empresa=empresa_actual).first()
    token = (config_ecom.telegram_bot_token or '').strip() if config_ecom else ''
    if not token:
        return JsonResponse({
            'success': False,
            'error': 'Primero configura el Token del Bot de Telegram en Preferencias → E-commerce.'
        })

    import html as html_lib
    from .telegram_utils import enviar_mensaje_telegram
    texto = (
        f"✅ <b>Prueba de conexión exitosa</b>\n"
        f"🏢 <b>Empresa:</b> {html_lib.escape(empresa_actual.nombre)}\n\n"
        f"Este chat está vinculado correctamente para recibir notificaciones automáticas de pedidos del E-commerce."
    )
    ok, err = enviar_mensaje_telegram(token, chat_id, texto)
    if not ok:
        return JsonResponse({'success': False, 'error': f'No se pudo enviar el mensaje: {err}'})

    return JsonResponse({'success': True, 'message': 'Mensaje de prueba enviado correctamente a Telegram.'})

