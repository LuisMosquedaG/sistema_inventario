from django.shortcuts import render, redirect, get_object_or_404
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.http import JsonResponse, HttpResponse
from django.core.paginator import Paginator
from django.forms.models import model_to_dict
from django.db import transaction
from decimal import Decimal
import openpyxl
from datetime import datetime
from collections import defaultdict
from panel.models import Empresa
from pedidos.models import Pedido, DetallePedido
from .models import SolicitudCompra, DetalleSolicitudCompra, HistorialSolicitudCompra
from core.models import Producto, DetalleReceta
from categorias.models import ListaPrecioCosto, Categoria as CategoriaCatalogo
from produccion.models import OrdenProduccion
from proveedores.models import Proveedor
from almacenes.models import Almacen
from preferencias.models import Moneda
from centros_costos.models import CentroCosto
from notificaciones.utils import crear_notificacion
from preferencias.permissions import require_sales_permission, user_has_purchase_permission

def _clean_id(val):
    if not val or str(val).strip().lower() in ('', 'null', 'none', 'undefined', '0'):
        return None
    try:
        return int(val)
    except (ValueError, TypeError):
        return None

@login_required(login_url='/login/')
def descargar_plantilla_solicitudes(request):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Plantilla Solicitudes"
    
    # Encabezados: Referencia ayuda a agrupar productos en una misma solicitud
    headers = [
        'Referencia (Ej: SOL-001)', 'Producto (Nombre o ID)', 'Cantidad', 
        'Proveedor (Nombre o ID)', 'Notas'
    ]
    
    ws.append(headers)
    
    # Ajustar ancho de columnas
    for col_idx, header in enumerate(headers, 1):
        ws.column_dimensions[openpyxl.utils.get_column_letter(col_idx)].width = len(header) + 5

    response = HttpResponse(content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response['Content-Disposition'] = 'attachment; filename="Plantilla_Solicitudes.xlsx"'
    wb.save(response)
    return response

@login_required(login_url='/login/')
def importar_solicitudes_ajax(request):
    if request.method == 'POST' and request.FILES.get('archivo_solicitudes'):
        empresa_actual = get_empresa_actual(request)
        excel_file = request.FILES['archivo_solicitudes']
        
        try:
            wb = openpyxl.load_workbook(excel_file)
            ws = wb.active
            rows = list(ws.iter_rows(values_only=True))
            
            if len(rows) < 2:
                return JsonResponse({'success': False, 'error': 'El archivo está vacío.'})
            
            data_rows = rows[1:]
            
            # Agrupar por Referencia
            solicitudes_data = {}
            for idx, row in enumerate(data_rows, start=2):
                if not any(row): continue
                ref = str(row[0] or f"TEMP-{idx}").strip()
                if ref not in solicitudes_data:
                    solicitudes_data[ref] = {
                        'notas': str(row[4] or '').strip(),
                        'items': []
                    }
                solicitudes_data[ref]['items'].append({
                    'prod_input': str(row[1] or '').strip(),
                    'cantidad': row[2] or 1,
                    'prov_input': str(row[3] or '').strip()
                })

            creadas = 0
            errores = []
            
            with transaction.atomic():
                # Obtener sucursal de la sesión
                sucursal_obj = None
                sucursal_id = request.session.get('sucursal_id')
                if sucursal_id:
                    from preferencias.models import Sucursal
                    try:
                        sucursal_obj = Sucursal.objects.get(id=sucursal_id, empresa=empresa_actual)
                    except Sucursal.DoesNotExist:
                        pass

                for ref, data in solicitudes_data.items():
                    try:
                        # Crear Solicitud
                        solicitud = SolicitudCompra.objects.create(
                            empresa=empresa_actual,
                            solicitante=request.user,
                            sucursal=sucursal_obj,
                            estado='borrador',
                            notas=data['notas']
                        )

                        # Crear Detalles
                        for item in data['items']:
                            # Buscar Producto
                            producto = None
                            if item['prod_input'].isdigit():
                                producto = Producto.objects.filter(id=int(item['prod_input']), empresa=empresa_actual).first()
                            if not producto:
                                producto = Producto.objects.filter(nombre__icontains=item['prod_input'], empresa=empresa_actual).first()
                            
                            if not producto:
                                errores.append(f"Ref {ref}: No se encontró el producto '{item['prod_input']}'.")
                                continue

                            # Buscar Proveedor (opcional)
                            proveedor = None
                            if item['prov_input']:
                                if item['prov_input'].isdigit():
                                    proveedor = Proveedor.objects.filter(id=int(item['prov_input']), empresa=empresa_actual).first()
                                if not proveedor:
                                    proveedor = Proveedor.objects.filter(razon_social__icontains=item['prov_input'], empresa=empresa_actual).first()

                            DetalleSolicitudCompra.objects.create(
                                solicitud=solicitud,
                                producto=producto,
                                cantidad_solicitada=item['cantidad'],
                                proveedor=proveedor,
                                costo_unitario=producto.precio_costo or 0
                            )
                        
                        creadas += 1
                    except Exception as e:
                        errores.append(f"Ref {ref}: {str(e)}")
            
            if creadas == 0 and errores:
                return JsonResponse({'success': False, 'error': f"Error: {errores[0]}"})

            msg = f'Importación exitosa. {creadas} solicitudes creadas.'
            if errores: msg += f' ({len(errores)} errores)'
            return JsonResponse({'success': True, 'message': msg})

        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)})
            
    return JsonResponse({'success': False, 'error': 'Solicitud inválida.'})

@login_required(login_url='/login/')
def exportar_solicitudes_excel(request):
    empresa_actual = get_empresa_actual(request)
    if not empresa_actual:
        return HttpResponse("No autorizado", status=403)

    # --- Filtrado ---
    q = request.GET.get('q', '')
    folio_solicitud = request.GET.get('folio_solicitud', '')
    folio_cotizacion = request.GET.get('folio_cotizacion', '')
    folio_pedido = request.GET.get('folio_pedido', '')
    proveedor_id = request.GET.get('proveedor_id', '')
    fecha_solicitud = request.GET.get('fecha_solicitud', '')
    estado = request.GET.get('estado', '')
    sucursal_id_filtro = request.GET.get('sucursal', '')

    solicitudes = SolicitudCompra.objects.filter(empresa=empresa_actual).select_related('pedido_origen', 'solicitante', 'sucursal').order_by('-fecha_creacion')

    from django.db.models import Q
    if q:
        solicitudes = solicitudes.filter(
            Q(id__icontains=q) | Q(pedido_origen__id__icontains=q) |
            Q(solicitante__username__icontains=q) | Q(estado__icontains=q)
        ).distinct()
    
    if folio_solicitud:
        clean_sol = folio_solicitud.upper().replace('SOL-', '').replace('SOL', '').strip()
        solicitudes = solicitudes.filter(id__icontains=clean_sol)
    if folio_cotizacion:
        clean_cot = folio_cotizacion.upper().replace('COT-', '').replace('COT', '').strip()
        solicitudes = solicitudes.filter(pedido_origen__cotizacion_origen_id__icontains=clean_cot)
    if folio_pedido:
        clean_ped = folio_pedido.upper().replace('PED-', '').replace('PED', '').strip()
        solicitudes = solicitudes.filter(pedido_origen__id__icontains=clean_ped)
    if proveedor_id and proveedor_id != 'all':
        solicitudes = solicitudes.filter(detalles__proveedor_id=proveedor_id).distinct()
    if estado:
        solicitudes = solicitudes.filter(estado=estado)
    if sucursal_id_filtro:
        solicitudes = solicitudes.filter(sucursal_id=sucursal_id_filtro)

    # --- Generar Excel ---
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Reporte de Solicitudes"

    headers = [
        'ID', 'Solicitante', 'Sucursal', 'Pedido Origen', 
        'Fecha Creación', 'Estado', 'Partidas', 'Notas'
    ]
    ws.append(headers)

    for s in solicitudes:
        ws.append([
            s.id, s.solicitante.get_full_name() or s.solicitante.username,
            s.sucursal.nombre if s.sucursal else "Principal",
            s.pedido_origen_id or "N/A",
            s.fecha_creacion.strftime('%Y-%m-%d %H:%M'),
            s.get_estado_display(),
            s.total_items,
            s.notas
        ])

    for col in ws.columns:
        max_length = 0
        column = col[0].column_letter
        for cell in col:
            try:
                if len(str(cell.value)) > max_length:
                    max_length = len(str(cell.value))
            except: pass
        ws.column_dimensions[column].width = max_length + 2

    response = HttpResponse(content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response['Content-Disposition'] = f'attachment; filename="Reporte_Solicitudes_{empresa_actual.nombre}.xlsx"'
    wb.save(response)
    return response

def get_empresa_actual(request):
    username = request.user.username
    if '@' in username:
        subdominio = username.split('@')[1]
        try:
            return Empresa.objects.get(subdominio=subdominio)
        except Empresa.DoesNotExist:
            return None
    return None

from django.db.models import Q
from proveedores.models import Proveedor

@login_required(login_url='/login/')
def dashboard_solicitudcompras(request):
    empresa_actual = get_empresa_actual(request)
    if not empresa_actual:
        return render(request, 'error_sin_empresa.html', status=403)

    # --- LÓGICA DE FILTRADO ---
    q = request.GET.get('q', '')
    folio_solicitud = request.GET.get('folio_solicitud', '')
    folio_cotizacion = request.GET.get('folio_cotizacion', '')
    folio_pedido = request.GET.get('folio_pedido', '')
    proveedor_id = request.GET.get('proveedor_id', '')
    fecha_solicitud = request.GET.get('fecha_solicitud', '')
    estado = request.GET.get('estado', '')
    sucursal_id_filtro = request.GET.get('sucursal', '')

    solicitudes = SolicitudCompra.objects.filter(empresa=empresa_actual).select_related('pedido_origen', 'solicitante', 'sucursal').order_by('-fecha_creacion')

    if q:
        solicitudes = solicitudes.filter(
            Q(id__icontains=q) |
            Q(pedido_origen__id__icontains=q) |
            Q(pedido_origen__cotizacion_origen_id__icontains=q) |
            Q(solicitante__username__icontains=q) |
            Q(estado__icontains=q) |
            Q(notas__icontains=q) |
            Q(detalles__producto__nombre__icontains=q)
        ).distinct()
    
    if folio_solicitud:
        clean_sol = folio_solicitud.upper().replace('SOL-', '').replace('SOL', '').strip()
        solicitudes = solicitudes.filter(id__icontains=clean_sol)
    if folio_cotizacion:
        clean_cot = folio_cotizacion.upper().replace('COT-', '').replace('COT', '').strip()
        solicitudes = solicitudes.filter(pedido_origen__cotizacion_origen_id__icontains=clean_cot)
    if folio_pedido:
        clean_ped = folio_pedido.upper().replace('PED-', '').replace('PED', '').strip()
        solicitudes = solicitudes.filter(pedido_origen__id__icontains=clean_ped)
    if proveedor_id and proveedor_id != 'all':
        solicitudes = solicitudes.filter(detalles__proveedor_id=proveedor_id).distinct()
    if fecha_solicitud:
        try:
            solicitudes = solicitudes.filter(fecha_creacion__date=fecha_solicitud)
        except:
            pass
    if estado:
        solicitudes = solicitudes.filter(estado=estado)
    if sucursal_id_filtro:
        solicitudes = solicitudes.filter(sucursal_id=sucursal_id_filtro)

    # Para el buscador visual de proveedor
    proveedor_nombre_display = ""
    if proveedor_id and proveedor_id != 'all':
        try:
            p_obj = Proveedor.objects.get(id=proveedor_id, empresa=empresa_actual)
            proveedor_nombre_display = p_obj.razon_social
        except:
            pass

    filtros = {
        'q': q,
        'folio_solicitud': folio_solicitud,
        'folio_cotizacion': folio_cotizacion,
        'folio_pedido': folio_pedido,
        'proveedor_id': proveedor_id,
        'proveedor_nombre': proveedor_nombre_display,
        'fecha_solicitud': fecha_solicitud,
        'estado': estado,
        'sucursal': sucursal_id_filtro
    }
    
    # PAGINACIÓN
    paginator = Paginator(solicitudes, 20)
    page_number = request.GET.get('page')
    page_obj = paginator.get_page(page_number)

    # --- FIN LÓGICA DE FILTRADO ---
    from preferencias.models import Sucursal
    sucursales_lista = Sucursal.objects.filter(empresa=empresa_actual).order_by('nombre')
    
    # --- NUEVO: Obtener catálogos para los selects del modal ---
    proveedores_activos = Proveedor.objects.filter(empresa=empresa_actual, estado='activo')
    todos_los_proveedores = Proveedor.objects.filter(empresa=empresa_actual)
    lista_almacenes = Almacen.objects.filter(empresa=empresa_actual).values('id', 'nombre')
    lista_monedas = Moneda.objects.filter(empresa=empresa_actual).values('id', 'siglas', 'simbolo')
    
    import re
    unidad_dict = dict(Producto.UNIDAD_OPCIONES)
    lista_productos_raw = list(Producto.objects.filter(empresa=empresa_actual).values('id', 'nombre', 'precio_costo', 'unidad_medida', 'iva'))
    lista_productos = []
    for p in lista_productos_raw:
        u_raw = p.get('unidad_medida') or 'H87'
        u_full = unidad_dict.get(u_raw, u_raw)
        m_u = re.search(r'\((.*?)\)', u_full)
        p['unidad_medida_display'] = m_u.group(1) if m_u else u_full
        lista_productos.append(p)

    listas_costos = ListaPrecioCosto.objects.filter(empresa=empresa_actual, tipo='costo', activo=True)
    todas_categorias = CategoriaCatalogo.objects.filter(empresa=empresa_actual)
    centros_costos = CentroCosto.para_usuario(empresa_actual, request.user)
    
    contexto = {
        'page_obj': page_obj,
        'proveedores': proveedores_activos,
        'todos_los_proveedores': todos_los_proveedores,
        'almacenes': list(lista_almacenes),
        'monedas': list(lista_monedas),
        'productos': list(lista_productos),
        'categorias_catalogo': todas_categorias,
        'listas_costos': listas_costos,
        'centros_costos': centros_costos,
        'sucursales': sucursales_lista,
        'filtros': filtros,
        'section': 'solicitudcompras'
    }
    return render(request, 'dashboard_solicitudcompras.html', contexto)

@login_required(login_url='/login/')
@require_sales_permission('pedidos', 'solicitar')
def crear_solicitud_desde_pedido(request, detalle_id):
    empresa_actual = get_empresa_actual(request)
    detalle = get_object_or_404(DetallePedido, id=detalle_id)
    
    # Seguridad: Verificar que el pedido pertenezca a la empresa
    pedido = get_object_or_404(Pedido, id=detalle.pedido.id, empresa=empresa_actual)

    # --- NUEVO: Validar si se requiere pago previo para solicitar ---
    from preferencias.permissions import user_has_sales_permission
    if user_has_sales_permission(request, 'pedidos', 'PagarParaPedido'):
        if pedido.pago_estado != 'pagado':
            error_msg = f'El pedido #{pedido.id} debe estar pagado para solicitar esta partida.'
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return JsonResponse({'success': False, 'error': error_msg})
            messages.error(request, error_msg)
            return redirect('dashboard_pedidos')
    # ----------------------------------------------------------------

    producto = detalle.producto

    # Verificamos si YA existe una solicitud abierta para este pedido para agrupar
    solicitud_existente = SolicitudCompra.objects.filter(
        pedido_origen=pedido, 
        estado='borrador', 
        empresa=empresa_actual
    ).first()

    if solicitud_existente:
        target_solicitud = solicitud_existente
    else:
        target_solicitud = SolicitudCompra.objects.create(
            pedido_origen=pedido, 
            solicitante=request.user, 
            empresa=empresa_actual, 
            sucursal=pedido.sucursal, # Hereda la sucursal del pedido
            centro_costo=getattr(pedido, 'centro_costo', None),
            estado='borrador',
            aplica_iva=pedido.aplica_iva
        )
        HistorialSolicitudCompra.objects.create(
            solicitud=target_solicitud,
            usuario=request.user,
            accion='creacion',
            comentario=f'Solicitud creada en Borrador desde Pedido #{pedido.id}.'
        )

    # --- INTELIGENCIA: ¿ES PRODUCCIÓN? ---
    if producto.tipo_abastecimiento == 'produccion':
        # Buscar un almacén válido (Prioridad: Sucursal Pedido -> Cualquier Almacén de Empresa)
        almacen_destino = Almacen.objects.filter(empresa=empresa_actual, sucursal=pedido.sucursal).first()
        if not almacen_destino:
            almacen_destino = Almacen.objects.filter(empresa=empresa_actual).first()

        if not almacen_destino:
            error_msg = f'No se pudo generar la orden de producción para "{producto.nombre}" porque no hay almacenes registrados. Por favor, cree un almacén primero.'
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return JsonResponse({'success': False, 'error': error_msg})
            messages.error(request, error_msg)
            return redirect('detalle_pedido', pedido_id=pedido.id)

        # 1. Crear la Orden de Producción vinculada al pedido (En Borrador)
        op = OrdenProduccion.objects.create(
            empresa=empresa_actual,
            producto=producto,
            cantidad=detalle.cantidad_solicitada,
            pedido_origen=pedido,
            solicitante=request.user,
            almacen=almacen_destino,
            estado='borrador',
            notas=f"Generada desde Pedido #{pedido.id} (Partida Individual)",
            sucursal=pedido.sucursal
        )

        # 2. Obtener Receta y copiar a DetalleOrdenProduccion
        receta = DetalleReceta.objects.filter(producto_padre=producto)
        
        if not receta.exists():
            error_msg = f'El producto "{producto.nombre}" es de producción pero NO TIENE RECETA. No se puede generar solicitud.'
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return JsonResponse({'success': False, 'error': error_msg})
            messages.error(request, error_msg)
            return redirect('dashboard_pedidos')

        # 3. Calcular necesidades y crear detalles
        items_a_solicitar = []
        for item in receta:
            # Copiar a la tabla de la orden específica
            from produccion.models import DetalleOrdenProduccion
            DetalleOrdenProduccion.objects.create(
                orden_produccion=op,
                producto=item.componente,
                cantidad=item.cantidad * detalle.cantidad_solicitada
            )

            componente = item.componente
            cantidad_necesaria = item.cantidad * detalle.cantidad_solicitada
            
            stock_componente = componente.stock_disponible
            
            if stock_componente < cantidad_necesaria:
                faltante = cantidad_necesaria - stock_componente
                items_a_solicitar.append({
                    'producto': componente,
                    'cantidad': faltante,
                    'costo': componente.precio_costo
                })

        if not items_a_solicitar:
            msg = f'Para producir {producto.nombre} ya tienes todos los componentes necesarios en stock. No se generó solicitud.'
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return JsonResponse({'success': True, 'message': msg})
            messages.info(request, msg)
            return redirect('dashboard_pedidos')

        # 3. Crear Detalles en la Solicitud
        for item in items_a_solicitar:
            # Verificar si ya existe ese componente en la solicitud actual para no duplicar
            det_existente = DetalleSolicitudCompra.objects.filter(
                solicitud=target_solicitud,
                producto=item['producto']
            ).first()
            
            if det_existente:
                det_existente.cantidad_solicitada += item['cantidad']
                det_existente.save()
            else:
                DetalleSolicitudCompra.objects.create(
                    solicitud=target_solicitud,
                    producto=item['producto'],
                    cantidad_solicitada=item['cantidad'],
                    costo_unitario=item['costo'],
                    detalle_pedido_origen=detalle # Vinculamos al pedido original
                )
        
        detalle.estado_linea = 'en_proceso' # Marcamos que ya se inició el trámite
        detalle.save()
        
        msg = f'Solicitud de componentes para "{producto.nombre}" generada correctamente.'
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': True, 'message': msg})
        messages.success(request, msg)

    else:
        # --- CASO NORMAL: COMPRAR EL PRODUCTO DIRECTO ---
        DetalleSolicitudCompra.objects.create(
            solicitud=target_solicitud,
            producto=producto,
            cantidad_solicitada=detalle.cantidad_solicitada,
            costo_unitario=producto.precio_costo,
            detalle_pedido_origen=detalle
        )
        
        detalle.estado_linea = 'en_proceso'
        detalle.save()
        
        msg = f'Producto "{producto.nombre}" agregado a la Solicitud #{target_solicitud.id}.'
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': True, 'message': msg})
        messages.success(request, msg)

    return redirect('dashboard_solicitudcompras')

def obtener_solicitud_json(request, solicitud_id):
    """Devuelve los datos de una solicitud específica para el Modal"""
    try:
        empresa_actual = get_empresa_actual(request) 
        solicitud = get_object_or_404(SolicitudCompra, id=solicitud_id, empresa=empresa_actual)
        
        # Convertimos el modelo principal a diccionario
        data = model_to_dict(solicitud)
        
        # --- Construir el objeto anidado del Pedido ---
        if solicitud.pedido_origen:
            data['pedido_origen'] = {
                'id': solicitud.pedido_origen.id,
                'cotizacion_origen_id': solicitud.pedido_origen.cotizacion_origen_id,
                'cliente': {
                    'nombre': solicitud.pedido_origen.cliente.nombre,
                    'apellidos': solicitud.pedido_origen.cliente.apellidos,
                    'razon_social': solicitud.pedido_origen.cliente.razon_social,
                    'nombre_completo': solicitud.pedido_origen.cliente.nombre_completo
                }
            }
        else:
            data['pedido_origen'] = None

        # --- CORRECCIÓN: Mantener lista plana para Edición y agrupada para Ver ---
        detalles_list = []
        detalles_agrupados = {}
        
        for det in solicitud.detalles.all().select_related('producto', 'proveedor', 'almacen', 'moneda', 'detalle_pedido_origen__producto', 'clase_costo'):
            # Info básica para ambos usos
            item_data = {
                'id': det.id,
                'producto_id': det.producto.id,
                'producto_nombre': det.producto.nombre,
                'cantidad': det.cantidad_solicitada,
                'proveedor_id': det.proveedor.id if det.proveedor else None,
                'proveedor_nombre': det.proveedor.razon_social if det.proveedor else 'No asignado',
                'sucursal_id': det.sucursal.id if det.sucursal else None,
                'sucursal_nombre': det.sucursal.nombre if det.sucursal else '',
                'almacen_id': det.almacen.id if det.almacen else None,
                'almacen_nombre': det.almacen.nombre if det.almacen else 'No asignado',
                'clase_costo_id': det.clase_costo.id if det.clase_costo else (det.producto.clase_costo_predeterminada.id if det.producto.clase_costo_predeterminada else None),
                'clase_costo_display': f"{det.clase_costo.codigo} - {det.clase_costo.nombre}" if det.clase_costo else (f"{det.producto.clase_costo_predeterminada.codigo} - {det.producto.clase_costo_predeterminada.nombre}" if det.producto.clase_costo_predeterminada else '--'),
                'costo_unitario': str(det.costo_unitario),
                'subtotal': str(det.subtotal),
                'iva_porcentaje': str(det.producto.iva or 0),
                'iva_monto': str(det.iva_monto),
                'total': str(det.total),
                'moneda_id': det.moneda.id if det.moneda else None,
                'moneda_siglas': det.moneda.siglas if det.moneda else 'MXN',
                'tipo_cambio': str(det.moneda.factor) if det.moneda else '1.0000',
                'lista_id': det.lista.id if det.lista else None,
                'unidad_compra': det.unidad_compra or '',
                'unidad_compra_display': det.unidad_compra_display,
                'factor_conversion': float(det.factor_conversion or 1.0),
                'cantidad_inventario': float(det.cantidad_inventario_calculada),
                'unidad_base': det.producto.get_unidad_medida_display() or det.producto.unidad_medida,
                'detalle_pedido_origen_id': det.detalle_pedido_origen.id if det.detalle_pedido_origen else None
            }
            
            # Agregar a lista plana (Edición)
            detalles_list.append(item_data)

            # Identificar el grupo (Visualización Árbol)
            if det.detalle_pedido_origen and det.detalle_pedido_origen.producto.tipo_abastecimiento == 'produccion':
                grupo_nombre = f"Producción de: {det.detalle_pedido_origen.producto.nombre}"
            else:
                grupo_nombre = "Compras Directas / Reabastecimiento"
            
            if grupo_nombre not in detalles_agrupados:
                detalles_agrupados[grupo_nombre] = []
                
            detalles_agrupados[grupo_nombre].append(item_data)
            
        data['detalles'] = detalles_list
        data['grupos'] = []
        # Asegurar que 'Compras Directas' aparezca al final si existe
        nombres_grupos = sorted([g for g in detalles_agrupados.keys() if g != "Compras Directas / Reabastecimiento"])
        if "Compras Directas / Reabastecimiento" in detalles_agrupados:
            nombres_grupos.append("Compras Directas / Reabastecimiento")
            
        for g_nom in nombres_grupos:
            data['grupos'].append({
                'nombre': g_nom,
                'items': detalles_agrupados[g_nom]
            })

        puede_ver_montos = user_has_purchase_permission(request, 'solicitudes', 'montos')
        data['puede_ver_montos'] = puede_ver_montos
        data['subtotal_total'] = str(solicitud.calcular_subtotal) if puede_ver_montos else '0.00'
        data['iva_total'] = str(solicitud.calcular_iva) if puede_ver_montos else '0.00'
        data['gran_total'] = str(solicitud.calcular_total) if puede_ver_montos else '0.00'
        data['centro_costo_id'] = solicitud.centro_costo_id
        data['centro_costo_nombre'] = f"[{solicitud.centro_costo.codigo}] {solicitud.centro_costo.nombre}" if solicitud.centro_costo else None
        data['solicitante_nombre'] = solicitud.solicitante.username.split('@')[0] if solicitud.solicitante else 'Sistema'
        data['fecha_creacion'] = solicitud.fecha_creacion.strftime('%d/%m/%Y %H:%M')
        data['estado_display'] = solicitud.get_estado_display()
        data['motivo_rechazo'] = solicitud.motivo_rechazo or ''
        data['historial'] = [{
            'id': h.id,
            'accion': h.accion,
            'accion_display': h.get_accion_display(),
            'usuario': f"{h.usuario.first_name} {h.usuario.last_name}".strip() if (h.usuario and (h.usuario.first_name or h.usuario.last_name)) else (h.usuario.username.split('@')[0] if h.usuario else 'Sistema'),
            'comentario': h.comentario or '',
            'fecha': h.fecha.strftime('%d/%m/%Y %H:%M'),
        } for h in solicitud.historial.all().select_related('usuario').order_by('-fecha')]

        return JsonResponse(data)
    
    except Exception as e:
        return JsonResponse({'error': str(e)}, status=400)

@login_required(login_url='/login/')
def actualizar_solicitud(request, solicitud_id):
    if request.method == 'POST':
        try:
            empresa_actual = get_empresa_actual(request)
            solicitud = get_object_or_404(SolicitudCompra, id=solicitud_id, empresa=empresa_actual)

            # SEGURIDAD: Solo editar si está en borrador, aprobada o rechazada
            if solicitud.estado not in ['borrador', 'aprobada', 'rechazada']:
                return JsonResponse({'success': False, 'error': 'Solo se pueden editar solicitudes en Borrador, Aprobada o Rechazada.'})

            # Si estaba aprobada o rechazada y se edita, regresa a borrador para nueva aprobación
            est_previo = solicitud.estado
            if solicitud.estado in ['aprobada', 'rechazada']:
                solicitud.estado = 'borrador'

            solicitud.aplica_iva = request.POST.get('aplica_iva') == 'on'
            solicitud.notas = request.POST.get('notas', '')
            cc_id = _clean_id(request.POST.get('centro_costo_id') or request.POST.get('centro_costo'))
            solicitud.centro_costo = CentroCosto.objects.filter(id=cc_id, empresa=empresa_actual).first() if cc_id else None
            solicitud.save()

            # Borrar y recrear detalles (simplificación para este ejemplo)
            solicitud.detalles.all().delete()

            productos_ids = request.POST.getlist('producto_id[]')
            cantidades = request.POST.getlist('cantidad[]')
            proveedores_ids = request.POST.getlist('proveedor_id[]')
            sucursales_ids = request.POST.getlist('sucursal_id[]') # <--- NUEVO
            costos = request.POST.getlist('costo_unitario[]')
            almacenes_ids = request.POST.getlist('almacen_id[]')
            monedas_ids = request.POST.getlist('moneda_id[]') 
            listas_ids = request.POST.getlist('lista_id[]')
            pedidos_det_ids = request.POST.getlist('pedido_det_id[]') 
            unidades_compra = request.POST.getlist('unidad_compra[]')
            factores_conv = request.POST.getlist('factor_conversion[]')
            cantidades_inv = request.POST.getlist('cantidad_inventario[]')

            from preferencias.models import Moneda
            from almacenes.models import Almacen

            moneda_default = Moneda.objects.filter(empresa=empresa_actual, siglas='MXN').first() or Moneda.objects.filter(empresa=empresa_actual).first()
            almacen_default = Almacen.objects.filter(empresa=empresa_actual).first()

            # Zip de todas las listas
            for i, (p_id, cant, prov_id, suc_id, cost, alm_id, mon_id, p_det_id, l_id) in enumerate(zip(productos_ids, cantidades, proveedores_ids, sucursales_ids, costos, almacenes_ids, monedas_ids, pedidos_det_ids, listas_ids)):
                clean_p_id = _clean_id(p_id)
                if clean_p_id:
                    u_compra = unidades_compra[i] if i < len(unidades_compra) else ''
                    try:
                        f_conv = Decimal(str(factores_conv[i])) if i < len(factores_conv) and factores_conv[i] else Decimal('1.0000')
                    except Exception:
                        f_conv = Decimal('1.0000')
                    try:
                        c_inv = Decimal(str(cantidades_inv[i])) if i < len(cantidades_inv) and cantidades_inv[i] else (Decimal(str(cant)) * f_conv)
                    except Exception:
                        c_inv = Decimal(str(cant)) * f_conv

                    mon_id_clean = _clean_id(mon_id) or (moneda_default.id if moneda_default else None)
                    alm_id_clean = _clean_id(alm_id) or (almacen_default.id if almacen_default else None)

                    DetalleSolicitudCompra.objects.create(
                        solicitud=solicitud,
                        producto_id=clean_p_id,
                        cantidad_solicitada=cant,
                        proveedor_id=_clean_id(prov_id),
                        sucursal_id=_clean_id(suc_id),
                        costo_unitario=cost,
                        almacen_id=alm_id_clean,
                        moneda_id=mon_id_clean,
                        lista_id=_clean_id(l_id),
                        unidad_compra=u_compra or None,
                        factor_conversion=f_conv,
                        cantidad_inventario=c_inv,
                        detalle_pedido_origen_id=_clean_id(p_det_id)
                    )
            
            coment_edicion = 'Solicitud editada por el usuario.'
            if est_previo == 'rechazada':
                coment_edicion = 'Solicitud corregida tras rechazo y devuelta a Borrador.'
            elif est_previo == 'aprobada':
                coment_edicion = 'Solicitud modificada tras aprobación y devuelta a Borrador.'

            HistorialSolicitudCompra.objects.create(
                solicitud=solicitud,
                usuario=request.user,
                accion='edicion',
                comentario=coment_edicion
            )

            messages.success(request, f'Solicitud #{solicitud.id} actualizada.')
            return JsonResponse({'success': True})

        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)})
    return JsonResponse({'success': False, 'error': 'Método no permitido'})

@login_required(login_url='/login/')
@transaction.atomic
def crear_solicitud_manual(request):
    if request.method == 'POST':
        try:
            empresa_actual = get_empresa_actual(request)
            if not empresa_actual:
                return JsonResponse({'success': False, 'error': 'Empresa no detectada'})

            # Asignar sucursal desde la sesión
            sucursal_obj = None
            sucursal_id = request.session.get('sucursal_id')
            if sucursal_id:
                from preferencias.models import Sucursal
                try:
                    sucursal_obj = Sucursal.objects.get(id=sucursal_id, empresa=empresa_actual)
                except Sucursal.DoesNotExist:
                    pass

            aplica_iva = request.POST.get('aplica_iva') == 'on'
            notas = request.POST.get('notas', '')
            raw_cc_id = request.POST.get('centro_costo_id') or request.POST.get('centro_costo')
            cc_obj = None
            if raw_cc_id and str(raw_cc_id).strip().isdigit():
                cc_obj = CentroCosto.objects.filter(id=int(raw_cc_id), empresa=empresa_actual).first()

            solicitud = SolicitudCompra.objects.create(
                solicitante=request.user,
                empresa=empresa_actual,
                sucursal=sucursal_obj,
                centro_costo=cc_obj,
                estado='borrador',
                notas=notas,
                aplica_iva=aplica_iva
            )

            HistorialSolicitudCompra.objects.create(
                solicitud=solicitud,
                usuario=request.user,
                accion='creacion',
                comentario='Solicitud creada manualmente en estado Borrador.'
            )

            productos_ids = request.POST.getlist('producto_id[]')
            cantidades = request.POST.getlist('cantidad[]')
            proveedores_ids = request.POST.getlist('proveedor_id[]')
            sucursales_ids = request.POST.getlist('sucursal_id[]')
            costos = request.POST.getlist('costo_unitario[]')
            almacenes_ids = request.POST.getlist('almacen_id[]')
            monedas_ids = request.POST.getlist('moneda_id[]')
            listas_ids = request.POST.getlist('lista_id[]')
            unidades_compra = request.POST.getlist('unidad_compra[]')
            factores_conv = request.POST.getlist('factor_conversion[]')
            cantidades_inv = request.POST.getlist('cantidad_inventario[]')
            clases_costos_ids = request.POST.getlist('clase_costo_id[]')

            from preferencias.models import Moneda
            from almacenes.models import Almacen

            moneda_default = Moneda.objects.filter(empresa=empresa_actual, siglas='MXN').first() or Moneda.objects.filter(empresa=empresa_actual).first()
            almacen_default = Almacen.objects.filter(empresa=empresa_actual).first()

            count = 0
            for i, (p_id, cant, prov_id, suc_id, cost, alm_id, mon_id, l_id) in enumerate(zip(productos_ids, cantidades, proveedores_ids, sucursales_ids, costos, almacenes_ids, monedas_ids, listas_ids)):
                clean_p_id = _clean_id(p_id)
                if clean_p_id:
                    u_compra = unidades_compra[i] if i < len(unidades_compra) else ''
                    try:
                        f_conv = Decimal(str(factores_conv[i])) if i < len(factores_conv) and factores_conv[i] else Decimal('1.0000')
                    except Exception:
                        f_conv = Decimal('1.0000')
                    try:
                        c_inv = Decimal(str(cantidades_inv[i])) if i < len(cantidades_inv) and cantidades_inv[i] else (Decimal(str(cant)) * f_conv)
                    except Exception:
                        c_inv = Decimal(str(cant)) * f_conv

                    mon_id_clean = _clean_id(mon_id) or (moneda_default.id if moneda_default else None)
                    alm_id_clean = _clean_id(alm_id) or (almacen_default.id if almacen_default else None)
                    clase_id_clean = _clean_id(clases_costos_ids[i]) if i < len(clases_costos_ids) else None

                    # Si no se pasó clase explícita, heredar la predeterminada del producto
                    if not clase_id_clean:
                        prod_obj = Producto.objects.filter(id=clean_p_id).first()
                        if prod_obj and prod_obj.clase_costo_predeterminada_id:
                            clase_id_clean = prod_obj.clase_costo_predeterminada_id

                    DetalleSolicitudCompra.objects.create(
                        solicitud=solicitud,
                        producto_id=clean_p_id,
                        cantidad_solicitada=cant,
                        proveedor_id=_clean_id(prov_id),
                        sucursal_id=_clean_id(suc_id),
                        costo_unitario=cost,
                        almacen_id=alm_id_clean,
                        moneda_id=mon_id_clean,
                        lista_id=_clean_id(l_id),
                        clase_costo_id=clase_id_clean,
                        unidad_compra=u_compra or None,
                        factor_conversion=f_conv,
                        cantidad_inventario=c_inv
                    )
                    count += 1
            
            if count == 0:
                raise ValueError("Debes agregar al menos un producto a la solicitud.")

            messages.success(request, f'Solicitud #{solicitud.id} creada correctamente.')
            return JsonResponse({'success': True})

        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)})
    return JsonResponse({'success': False, 'error': 'Método no permitido'})

@login_required(login_url='/login/')
@transaction.atomic
def aprobar_solicitud(request, solicitud_id):
    empresa_actual = get_empresa_actual(request)
    solicitud = get_object_or_404(SolicitudCompra, id=solicitud_id, empresa=empresa_actual)

    if not user_has_purchase_permission(request, 'solicitudes', 'aprobar'):
        msg = 'No cuentas con permiso para aprobar solicitudes de compra.'
        if request.headers.get('x-requested-with') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'error': msg}, status=403)
        messages.error(request, msg)
        return redirect('dashboard_solicitudcompras')

    if solicitud.estado != 'borrador':
        msg = 'Solo se pueden aprobar solicitudes en estado Borrador.'
        if request.headers.get('x-requested-with') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'error': msg})
        messages.warning(request, msg)
        return redirect('dashboard_solicitudcompras')

    if not solicitud.detalles.exists():
        msg = 'La solicitud no contiene ninguna partida.'
        if request.headers.get('x-requested-with') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'error': msg})
        messages.error(request, msg)
        return redirect('dashboard_solicitudcompras')

    # Validar que cada partida tenga proveedor, almacén, costo y moneda
    for det in solicitud.detalles.select_related('producto', 'proveedor', 'almacen', 'moneda'):
        faltantes = []
        if not det.proveedor:
            faltantes.append('Proveedor')
        if not det.almacen:
            faltantes.append('Almacén')
        if not det.moneda:
            faltantes.append('Moneda')
        if det.costo_unitario is None or det.costo_unitario <= 0:
            faltantes.append('Costo unitario mayor a 0')

        if faltantes:
            error_msg = f"En el producto '{det.producto.nombre}' faltan datos requeridos: {', '.join(faltantes)}."
            if request.headers.get('x-requested-with') == 'XMLHttpRequest':
                return JsonResponse({'success': False, 'error': error_msg})
            messages.error(request, error_msg)
            return redirect('dashboard_solicitudcompras')

    solicitud.estado = 'aprobada'
    solicitud.save()

    HistorialSolicitudCompra.objects.create(
        solicitud=solicitud,
        usuario=request.user,
        accion='aprobacion',
        comentario='Solicitud aprobada con partidas validadas.'
    )

    crear_notificacion(
        empresa=empresa_actual,
        mensaje=f"La Solicitud #{solicitud.id} ha sido aprobada.",
        actor=request.user,
        propietario=solicitud.solicitante
    )

    msg = f'Solicitud SOL-{solicitud.id:04d} aprobada correctamente.'
    if request.headers.get('x-requested-with') == 'XMLHttpRequest':
        return JsonResponse({'success': True, 'message': msg})

    messages.success(request, msg)
    return redirect('dashboard_solicitudcompras')

@login_required(login_url='/login/')
@transaction.atomic
def rechazar_solicitud(request, solicitud_id):
    empresa_actual = get_empresa_actual(request)
    solicitud = get_object_or_404(SolicitudCompra, id=solicitud_id, empresa=empresa_actual)

    if not user_has_purchase_permission(request, 'solicitudes', 'rechazar'):
        msg = 'No cuentas con permiso para rechazar solicitudes de compra.'
        if request.headers.get('x-requested-with') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'error': msg}, status=403)
        messages.error(request, msg)
        return redirect('dashboard_solicitudcompras')

    if solicitud.estado != 'borrador':
        msg = 'Solo se pueden rechazar solicitudes en estado Borrador.'
        if request.headers.get('x-requested-with') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'error': msg})
        messages.warning(request, msg)
        return redirect('dashboard_solicitudcompras')

    motivo = request.POST.get('motivo', '').strip()
    if not motivo:
        msg = 'Debes ingresar un motivo o comentario para rechazar la solicitud.'
        if request.headers.get('x-requested-with') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'error': msg})
        messages.error(request, msg)
        return redirect('dashboard_solicitudcompras')

    solicitud.estado = 'rechazada'
    solicitud.motivo_rechazo = motivo
    solicitud.save()

    HistorialSolicitudCompra.objects.create(
        solicitud=solicitud,
        usuario=request.user,
        accion='rechazo',
        comentario=motivo
    )

    crear_notificacion(
        empresa=empresa_actual,
        mensaje=f"La Solicitud #{solicitud.id} ha sido rechazada: {motivo}",
        actor=request.user,
        propietario=solicitud.solicitante
    )

    msg = f'Solicitud SOL-{solicitud.id:04d} rechazada con éxito.'
    if request.headers.get('x-requested-with') == 'XMLHttpRequest':
        return JsonResponse({'success': True, 'message': msg})

    messages.success(request, msg)
    return redirect('dashboard_solicitudcompras')

@login_required(login_url='/login/')
@transaction.atomic 
def autorizar_solicitud(request, solicitud_id):
    empresa_actual = get_empresa_actual(request)
    solicitud = get_object_or_404(SolicitudCompra, id=solicitud_id, empresa=empresa_actual)

    if not user_has_purchase_permission(request, 'solicitudes', 'autorizar'):
        msg = 'No cuentas con permiso para autorizar solicitudes de compra.'
        if request.headers.get('x-requested-with') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'error': msg}, status=403)
        messages.error(request, msg)
        return redirect('dashboard_solicitudcompras')

    if solicitud.estado != 'aprobada':
        if request.headers.get('x-requested-with') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'error': 'Solo se pueden autorizar solicitudes en estado Aprobada.'})
        messages.warning(request, 'Solo se pueden autorizar solicitudes en estado Aprobada.')
        return redirect('dashboard_solicitudcompras')

    # 1. Validar que todas las partidas tengan proveedor, almacén y moneda
    for det in solicitud.detalles.all():
        if not det.proveedor or not det.almacen or not det.moneda:
            error_msg = f'Faltan datos (Proveedor, Almacén o Moneda) en el producto {det.producto.nombre}.'
            if request.headers.get('x-requested-with') == 'XMLHttpRequest':
                return JsonResponse({'success': False, 'error': error_msg})
            messages.error(request, error_msg)
            return redirect('dashboard_solicitudcompras')

    # 2. Agrupar ítems por (Proveedor, Sucursal, Moneda, Almacén)
    items_agrupados = defaultdict(list)
    for det in solicitud.detalles.all():
        llave = (det.proveedor, det.sucursal, det.moneda, det.almacen)
        items_agrupados[llave].append(det)

    # Validación de Control Activo de Disponibilidad (SAP Availability Control)
    val_presupuesto = None
    puede_sobregirar = True
    if solicitud.centro_costo:
        total_sol_mxn = Decimal('0.00')
        for det in solicitud.detalles.all():
            costo = Decimal(str(det.costo_unitario or 0))
            cant = Decimal(str(det.cantidad_solicitada or 0))
            sub = costo * cant
            if solicitud.aplica_iva:
                sub *= Decimal('1.16')
            tc = (det.moneda.tipo_cambio if (det.moneda and det.moneda.tipo_cambio) else Decimal('1.0000'))
            total_sol_mxn += sub * tc

        val_presupuesto = solicitud.centro_costo.validar_disponibilidad(monto_nuevo=total_sol_mxn)
        from preferencias.permissions import is_admin_or_superuser, user_has_centros_costos_permission
        puede_sobregirar = is_admin_or_superuser(request.user) or user_has_centros_costos_permission(request, 'centros_costos', 'autorizar_sobregiro')

    # 3. Si es una previsualización (AJAX)
    if request.GET.get('preview') == '1':
        desglose = []
        # Agrupamos por proveedor para el mensaje de alerta
        conteo_por_proveedor = defaultdict(int)
        for (prov, suc, mon, alm) in items_agrupados.keys():
            conteo_por_proveedor[prov.razon_social] += 1

        for prov_nombre, total_oc in conteo_por_proveedor.items():
            desglose.append({
                'proveedor': prov_nombre,
                'total_oc': total_oc
            })

        return JsonResponse({
            'success': True,
            'total_ordenes': len(items_agrupados),
            'desglose': desglose,
            'presupuesto_alerta': val_presupuesto.get('mensaje') if (val_presupuesto and val_presupuesto.get('excede')) else None,
            'presupuesto_bloquea': (val_presupuesto.get('bloquea') and not puede_sobregirar) if val_presupuesto else False
        })

    # 4. Procesar creación física (POST)
    if request.method == 'POST':
        if val_presupuesto and val_presupuesto.get('bloquea') and not puede_sobregirar:
            return JsonResponse({'success': False, 'error': val_presupuesto.get('mensaje')}, status=400)

        from compras.models import OrdenCompra, DetalleCompra, HistorialOrdenCompra

        ordenes_creadas_count = 0
        for (proveedor, sucursal, moneda, almacen), lista_detalles in items_agrupados.items():
            nueva_oc = OrdenCompra.objects.create(
                proveedor=proveedor,
                sucursal=sucursal, # Esta es la sucursal del proveedor
                usuario=request.user,
                empresa=empresa_actual,
                sucursal_empresa=solicitud.sucursal, # Hereda la sucursal de la empresa de la solicitud
                centro_costo=solicitud.centro_costo, # Hereda el centro de costo de la solicitud
                estado='borrador',
                almacen_destino=almacen,
                moneda=moneda,
                tipo_cambio=moneda.factor if moneda else 1.0000,
                notas=f"Generada desde Solicitud #{solicitud.id}.",
                solicitud_origen=solicitud 
            )

            for det_solicitud in lista_detalles:
                clase_partida = det_solicitud.clase_costo or det_solicitud.producto.clase_costo_predeterminada
                DetalleCompra.objects.create(
                    orden_compra=nueva_oc,
                    producto=det_solicitud.producto,
                    cantidad=det_solicitud.cantidad_solicitada,
                    precio_costo=det_solicitud.costo_unitario,
                    unidad_compra=det_solicitud.unidad_compra,
                    factor_conversion=det_solicitud.factor_conversion,
                    cantidad_inventario=det_solicitud.cantidad_inventario_calculada,
                    clase_costo=clase_partida,
                    detalle_pedido_origen=det_solicitud.detalle_pedido_origen
                )

                if det_solicitud.detalle_pedido_origen:
                    det_solicitud.detalle_pedido_origen.estado_linea = 'comprado'
                    det_solicitud.detalle_pedido_origen.save()

            ordenes_creadas_count += 1

            HistorialOrdenCompra.objects.create(
                orden_compra=nueva_oc,
                usuario=request.user,
                accion='creacion',
                comentario=f'Generada desde Solicitud SOL-{solicitud.id:04d}.'
            )

        solicitud.estado = 'atendida'
        solicitud.save()

        HistorialSolicitudCompra.objects.create(
            solicitud=solicitud,
            usuario=request.user,
            accion='autorizacion',
            comentario=f'Se generaron {ordenes_creadas_count} órdenes de compra.'
        )

        # NOTIFICACIÓN
        crear_notificacion(
            empresa=empresa_actual,
            mensaje=f"La Solicitud #{solicitud.id} ha sido autorizada y se generaron {ordenes_creadas_count} órdenes de compra.",
            actor=request.user,
            propietario=solicitud.solicitante
        )

        msg = f'Solicitud autorizada. Se generaron {ordenes_creadas_count} órdenes de compra.'
        if request.headers.get('x-requested-with') == 'XMLHttpRequest':
            return JsonResponse({'success': True, 'message': msg})

        messages.success(request, msg)
        return redirect('dashboard_solicitudcompras')

    return redirect('dashboard_solicitudcompras')

@login_required(login_url='/login/')
@transaction.atomic
def cancelar_solicitud(request, solicitud_id):
    """
    Cancela una solicitud de compra y libera las partidas del pedido origen
    para que puedan ser solicitadas nuevamente.
    """
    empresa_actual = get_empresa_actual(request)
    solicitud = get_object_or_404(SolicitudCompra, id=solicitud_id, empresa=empresa_actual)

    if solicitud.estado == 'atendida':
        msg = "No se puede cancelar una solicitud que ya ha sido autorizada (OC generada)."
        if request.headers.get('x-requested-with') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'error': msg})
        messages.error(request, msg)
        return redirect('dashboard_solicitudcompras')

    if solicitud.estado == 'cancelada':
        msg = "Esta solicitud ya está cancelada."
        if request.headers.get('x-requested-with') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'error': msg})
        messages.warning(request, msg)
        return redirect('dashboard_solicitudcompras')

    # 1. Liberar las partidas del pedido
    from almacenes.models import Inventario
    detalles_solicitud = solicitud.detalles.all()
    for detalle in detalles_solicitud:
        if detalle.detalle_pedido_origen:
            detalle_pedido = detalle.detalle_pedido_origen
            
            # Si estaba reservado, liberar el stock físico en el inventario
            if detalle_pedido.estado_linea == 'reservado':
                # Buscamos el inventario en el almacén que corresponda (o el primero con reserva)
                # Intentamos ser específicos si el detalle_pedido tuviera almacén, si no, buscamos por producto
                inv_reserva = Inventario.objects.filter(
                    producto=detalle_pedido.producto,
                    reservado__gt=0
                ).first()
                if inv_reserva:
                    inv_reserva.reservado = max(0, inv_reserva.reservado - detalle_pedido.cantidad_solicitada)
                    inv_reserva.save()

            # Revertir al estado original de abastecimiento según el tipo de producto
            # Ampliamos para que cualquier estado que no sea el final (completo) se libere
            if detalle_pedido.estado_linea in ['en_proceso', 'comprado', 'reservado', 'pendiente']:
                if detalle_pedido.producto.tipo_abastecimiento == 'produccion':
                    detalle_pedido.estado_linea = 'produccion'
                else:
                    detalle_pedido.estado_linea = 'compra'
                detalle_pedido.save()
    
    # 2. Si la solicitud tiene un pedido_origen, y se generaron órdenes de producción
    # en borrador vinculadas a este pedido, también las cancelamos para no duplicar.
    if solicitud.pedido_origen:
        from produccion.models import OrdenProduccion
        # También verificamos si el pedido estaba en 'completo' y lo regresamos a 'revision'
        if solicitud.pedido_origen.estado == 'completo':
            solicitud.pedido_origen.estado = 'revision'
            solicitud.pedido_origen.save()

        ordenes_produccion = OrdenProduccion.objects.filter(
            pedido_origen=solicitud.pedido_origen,
            estado='borrador',
            empresa=empresa_actual
        )
        for op in ordenes_produccion:
            op.estado = 'cancelado'
            op.save()

    # 3. Marcar solicitud como cancelada
    solicitud.estado = 'cancelada'
    solicitud.save()

    HistorialSolicitudCompra.objects.create(
        solicitud=solicitud,
        usuario=request.user,
        accion='cancelacion',
        comentario='Solicitud cancelada y partidas liberadas.'
    )

    # NOTIFICACIÓN
    crear_notificacion(
        empresa=empresa_actual,
        mensaje=f"La Solicitud #{solicitud.id} ha sido CANCELADA y las partidas del pedido liberadas.",
        actor=request.user,
        propietario=solicitud.solicitante
    )
    
    # Notificar también al vendedor del pedido si es una persona distinta
    if solicitud.pedido_origen and solicitud.pedido_origen.vendedor != solicitud.solicitante:
        crear_notificacion(
            empresa=empresa_actual,
            mensaje=f"La solicitud vinculada al Pedido #{solicitud.pedido_origen.id} ha sido CANCELADA.",
            actor=request.user,
            propietario=solicitud.pedido_origen.vendedor
        )

    msg = f'Solicitud SOL-{solicitud.id:04d} cancelada correctamente.'
    if request.headers.get('x-requested-with') == 'XMLHttpRequest':
        return JsonResponse({'success': True, 'message': msg})

    messages.success(request, msg)
    return redirect('dashboard_solicitudcompras')

@login_required
def imprimir_solicitud(request, pk):
    """Genera la vista para impresión de solicitud de compra (PDF)"""
    empresa_actual = get_empresa_actual(request)
    solicitud = get_object_or_404(SolicitudCompra, id=pk, empresa=empresa_actual)

    # Limpiar nombre del solicitante
    solicitante_nombre = solicitud.solicitante.get_full_name()
    if not solicitante_nombre:
        solicitante_nombre = solicitud.solicitante.username.split('@')[0]

    # --- Lógica de Agrupación (Árbol) ---
    detalles_agrupados = {}
    for det in solicitud.detalles.all().select_related('producto', 'proveedor', 'almacen', 'moneda', 'detalle_pedido_origen__producto'):
        if det.detalle_pedido_origen and det.detalle_pedido_origen.producto.tipo_abastecimiento == 'produccion':
            grupo_nombre = f"Producción de: {det.detalle_pedido_origen.producto.nombre}"
        else:
            grupo_nombre = "Compras Directas / Reabastecimiento"
        
        if grupo_nombre not in detalles_agrupados:
            detalles_agrupados[grupo_nombre] = []
        detalles_agrupados[grupo_nombre].append(det)

    grupos_final = []
    nombres_grupos = sorted([g for g in detalles_agrupados.keys() if g != "Compras Directas / Reabastecimiento"])
    if "Compras Directas / Reabastecimiento" in detalles_agrupados:
        nombres_grupos.append("Compras Directas / Reabastecimiento")
        
    for g_nom in nombres_grupos:
        grupos_final.append({
            'nombre': g_nom,
            'items': detalles_agrupados[g_nom],
            'es_directo': g_nom == "Compras Directas / Reabastecimiento"
        })

    context = {
        'solicitud': solicitud,
        'empresa': empresa_actual,
        'solicitante_nombre': solicitante_nombre,
        'grupos': grupos_final,
        'puede_ver_montos': user_has_purchase_permission(request, 'solicitudes', 'montos'),
    }
    return render(request, 'solicitudcompras/imprimir_solicitud.html', context)
