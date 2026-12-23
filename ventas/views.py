from django.shortcuts import render, redirect, get_object_or_404
from django.http import JsonResponse, HttpResponse
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.views.decorators.http import require_POST
from django.core.paginator import Paginator
from django.utils import timezone
from django.db import transaction
from django.db.models import F, Q, Sum
from decimal import Decimal
import json
import openpyxl
from datetime import datetime

from .models import OrdenVenta, DetalleOrdenVenta
from pedidos.models import Pedido, DetallePedido
from panel.models import Empresa
from almacenes.models import Inventario, Almacen, Kardex
from core.models import Producto, Transaccion
from clientes.models import Cliente
from recepciones.models import DetalleRecepcionExtra
from notificaciones.utils import crear_notificacion
from preferencias.permissions import require_sales_permission, user_has_sales_permission

def get_empresa_actual(request):
    username = request.user.username
    if '@' in username:
        subdominio = username.split('@')[1]
        try:
            return Empresa.objects.get(subdominio=subdominio)
        except Empresa.DoesNotExist:
            return None
    return None

@login_required(login_url='/login/')
@require_sales_permission('salidas', 'crear')
def descargar_plantilla_salidas(request):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Plantilla Salidas"
    
    # Encabezados: Referencia ayuda a agrupar productos en una misma orden de salida
    headers = [
        'Referencia (Ej: OS-001)', 'Cliente (Nombre o ID)', 'Fecha (YYYY-MM-DD)', 
        'Direccion Envio', 'Producto (Nombre o ID)', 'Cantidad', 'Precio Unitario'
    ]
    
    ws.append(headers)
    
    # Ajustar ancho de columnas
    for col_idx, header in enumerate(headers, 1):
        ws.column_dimensions[openpyxl.utils.get_column_letter(col_idx)].width = len(header) + 5

    response = HttpResponse(content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response['Content-Disposition'] = 'attachment; filename="Plantilla_Salidas.xlsx"'
    wb.save(response)
    return response

@login_required(login_url='/login/')
@require_sales_permission('salidas', 'crear', json_response=True)
def importar_salidas_ajax(request):
    if request.method == 'POST' and request.FILES.get('archivo_salidas'):
        empresa_actual = get_empresa_actual(request)
        excel_file = request.FILES['archivo_salidas']
        
        try:
            from datetime import datetime
            wb = openpyxl.load_workbook(excel_file)
            ws = wb.active
            rows = list(ws.iter_rows(values_only=True))
            
            if len(rows) < 2:
                return JsonResponse({'success': False, 'error': 'El archivo está vacío o no tiene datos.'})
            
            data_rows = rows[1:]
            
            # Agrupar por Referencia
            salidas_data = {}
            for idx, row in enumerate(data_rows, start=2):
                if not any(row): continue
                ref = str(row[0] or f"TEMP-{idx}").strip()
                if ref not in salidas_data:
                    salidas_data[ref] = {
                        'cliente_input': str(row[1] or '').strip(),
                        'fecha_raw': row[2],
                        'direccion': str(row[3] or '').strip(),
                        'items': []
                    }
                salidas_data[ref]['items'].append({
                    'prod_input': str(row[4] or '').strip(),
                    'cantidad': row[5] or 1,
                    'precio': row[6] or 0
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

                for ref, data in salidas_data.items():
                    try:
                        # Buscar Cliente
                        cliente = None
                        if data['cliente_input'].isdigit():
                            cliente = Cliente.objects.filter(id=int(data['cliente_input']), empresa=empresa_actual).first()
                        if not cliente:
                            cliente = Cliente.objects.filter(
                                Q(nombre__icontains=data['cliente_input']) | 
                                Q(apellidos__icontains=data['cliente_input']) | 
                                Q(razon_social__icontains=data['cliente_input']),
                                empresa=empresa_actual
                            ).first()
                        
                        if not cliente:
                            errores.append(f"Ref {ref}: No se encontró el cliente '{data['cliente_input']}'.")
                            continue

                        # Crear Orden de Venta (Salida)
                        orden = OrdenVenta.objects.create(
                            empresa=empresa_actual,
                            cliente=cliente,
                            vendedor=request.user,
                            sucursal=sucursal_obj,
                            estado='borrador',
                            direccion_envio=data['direccion']
                        )

                        # Crear Detalles
                        for item in data['items']:
                            producto = None
                            if item['prod_input'].isdigit():
                                producto = Producto.objects.filter(id=int(item['prod_input']), empresa=empresa_actual).first()
                            if not producto:
                                producto = Producto.objects.filter(nombre__icontains=item['prod_input'], empresa=empresa_actual).first()
                            
                            if producto:
                                DetalleOrdenVenta.objects.create(
                                    orden_venta=orden,
                                    producto=producto,
                                    cantidad=item['cantidad'],
                                    precio_unitario=item['precio']
                                )
                        
                        creadas += 1
                    except Exception as e:
                        errores.append(f"Ref {ref}: {str(e)}")
            
            if creadas == 0 and errores:
                return JsonResponse({'success': False, 'error': f"No se pudo importar nada. Errores: {', '.join(errores[:2])}"})

            msg = f'Importación exitosa. {creadas} órdenes de salida creadas.'
            if errores: msg += f' ({len(errores)} errores)'
            return JsonResponse({'success': True, 'message': msg})

        except Exception as e:
            return JsonResponse({'success': False, 'error': f'Error al procesar: {str(e)}'})
            
    return JsonResponse({'success': False, 'error': 'Solicitud inválida.'})

@login_required(login_url='/login/')
@require_sales_permission('salidas', 'ver')
def exportar_salidas_excel(request):
    empresa_actual = get_empresa_actual(request)
    if not empresa_actual:
        return HttpResponse("No autorizado", status=403)

    # --- LÓGICA DE FILTRADO (Igual que dashboard_ventas) ---
    q = request.GET.get('q', '')
    folio_salida = request.GET.get('folio_salida', '')
    folio_cotizacion = request.GET.get('folio_cotizacion', '')
    folio_pedido = request.GET.get('folio_pedido', '')
    cliente_id = request.GET.get('cliente_id', '')
    estado = request.GET.get('estado', '')
    sucursal_id_filtro = request.GET.get('sucursal', '')

    ordenes = OrdenVenta.objects.filter(empresa=empresa_actual).select_related('pedido_origen', 'cliente', 'sucursal').order_by('-fecha_creacion')

    if q:
        ordenes = ordenes.filter(
            Q(id__icontains=q) | Q(pedido_origen__id__icontains=q) |
            Q(cliente__razon_social__icontains=q) | Q(cliente__nombre__icontains=q) |
            Q(estado__icontains=q)
        ).distinct()
    
    if folio_salida:
        clean_os = folio_salida.upper().replace('OS-', '').replace('OS', '').strip()
        ordenes = ordenes.filter(id__icontains=clean_os)
    if folio_cotizacion:
        clean_cot = folio_cotizacion.upper().replace('COT-', '').replace('COT', '').strip()
        ordenes = ordenes.filter(pedido_origen__cotizacion_origen_id__icontains=clean_cot)
    if folio_pedido:
        clean_ped = folio_pedido.upper().replace('PED-', '').replace('PED', '').strip()
        ordenes = ordenes.filter(pedido_origen__id__icontains=clean_ped)
        
    if cliente_id and cliente_id != 'all':
        ordenes = ordenes.filter(cliente_id=cliente_id)
    if estado:
        ordenes = ordenes.filter(estado=estado)
    if sucursal_id_filtro:
        ordenes = ordenes.filter(sucursal_id=sucursal_id_filtro)

    # --- Generación del Excel ---
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Reporte de Salidas"

    headers = [
        'ID', 'Folio', 'Cliente', 'Vendedor', 'Sucursal', 'Pedido Origen', 
        'Fecha Creación', 'Estado', 'Total', 'Dirección Envío'
    ]
    ws.append(headers)

    for o in ordenes:
        cliente_str = o.cliente.razon_social if o.cliente.razon_social else f"{o.cliente.nombre} {o.cliente.apellidos}"
        ws.append([
            o.id, o.folio_display, cliente_str, o.vendedor.get_full_name() or o.vendedor.username,
            o.sucursal.nombre if o.sucursal else "Principal",
            o.pedido_origen_id or "Directa",
            o.fecha_creacion.strftime('%Y-%m-%d %H:%M'),
            o.get_estado_display(),
            o.total_orden,
            o.direccion_envio
        ])

    # Ajustar ancho de columnas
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
    response['Content-Disposition'] = f'attachment; filename="Reporte_Salidas_{empresa_actual.nombre}.xlsx"'
    wb.save(response)
    return response

@login_required
@require_sales_permission('salidas', 'ver')
def dashboard_ventas(request):
    empresa_actual = get_empresa_actual(request)
    if not empresa_actual:
        return render(request, 'error_sin_empresa.html', status=403)

    # --- LÓGICA DE FILTRADO ---
    q = request.GET.get('q', '')
    folio_salida = request.GET.get('folio_salida', '')
    folio_cotizacion = request.GET.get('folio_cotizacion', '')
    folio_pedido = request.GET.get('folio_pedido', '')
    fecha_salida = request.GET.get('fecha_salida', '')
    cliente_id = request.GET.get('cliente_id', '')
    estado = request.GET.get('estado', '')
    sucursal_id_filtro = request.GET.get('sucursal', '')

    ordenes = OrdenVenta.objects.filter(empresa=empresa_actual).select_related('pedido_origen', 'cliente', 'sucursal').order_by('-fecha_creacion')

    if q:
        ordenes = ordenes.filter(
            Q(id__icontains=q) |
            Q(pedido_origen__id__icontains=q) |
            Q(pedido_origen__cotizacion_origen_id__icontains=q) |
            Q(cliente__razon_social__icontains=q) |
            Q(cliente__nombre__icontains=q) |
            Q(cliente__apellidos__icontains=q) |
            Q(estado__icontains=q) |
            Q(detalles__producto__nombre__icontains=q)
        ).distinct()
    
    if folio_salida:
        clean_os = folio_salida.upper().replace('OS-', '').replace('OS', '').strip()
        ordenes = ordenes.filter(id__icontains=clean_os)
    if folio_cotizacion:
        clean_cot = folio_cotizacion.upper().replace('COT-', '').replace('COT', '').strip()
        ordenes = ordenes.filter(pedido_origen__cotizacion_origen_id__icontains=clean_cot)
    if folio_pedido:
        clean_ped = folio_pedido.upper().replace('PED-', '').replace('PED', '').strip()
        ordenes = ordenes.filter(pedido_origen__id__icontains=clean_ped)
        
    if cliente_id and cliente_id != 'all':
        ordenes = ordenes.filter(cliente_id=cliente_id)
    if fecha_salida:
        try:
            ordenes = ordenes.filter(fecha_creacion__date=fecha_salida)
        except:
            pass
    if estado:
        ordenes = ordenes.filter(estado=estado)
    if sucursal_id_filtro:
        ordenes = ordenes.filter(sucursal_id=sucursal_id_filtro)

    # Para el buscador visual
    cliente_nombre_display = ""
    if cliente_id and cliente_id != 'all':
        try:
            c_obj = Cliente.objects.get(id=cliente_id, empresa=empresa_actual)
            cliente_nombre_display = c_obj.razon_social if c_obj.razon_social else f"{c_obj.nombre} {c_obj.apellidos}"
        except:
            pass

    filtros = {
        'q': q,
        'folio_salida': folio_salida,
        'folio_cotizacion': folio_cotizacion,
        'folio_pedido': folio_pedido,
        'fecha_salida': fecha_salida,
        'cliente_id': cliente_id,
        'cliente_nombre': cliente_nombre_display,
        'estado': estado,
        'sucursal': sucursal_id_filtro
    }
    # --- FIN LÓGICA DE FILTRADO ---
    from preferencias.models import Sucursal
    sucursales_lista = Sucursal.objects.filter(empresa=empresa_actual).order_by('nombre')

    paginator = Paginator(ordenes, 20)
    page_number = request.GET.get('page')
    page_obj = paginator.get_page(page_number)

    cotizaciones_ids = set()
    for orden in page_obj:
        if orden.pedido_origen and orden.pedido_origen.cotizacion_origen_id:
            cotizaciones_ids.add(orden.pedido_origen.cotizacion_origen_id)
    
    fechas_map = {}
    if cotizaciones_ids:
        from cotizaciones.models import Cotizacion 
        datos_cot = Cotizacion.objects.filter(id__in=cotizaciones_ids).values('id', 'creado_en')
        for dato in datos_cot:
            fechas_map[dato['id']] = dato['creado_en']

    for orden in page_obj:
        orden.fecha_cotizacion_display = None
        if orden.pedido_origen and orden.pedido_origen.cotizacion_origen_id:
            orden.fecha_cotizacion_display = fechas_map.get(orden.pedido_origen.cotizacion_origen_id)

    # LISTA DE ALMACENES PARA EL MODAL (Filtrado por sucursal si hay filtro activo)
    almacenes_qs = empresa_actual.almacen_set.all()
    if sucursal_id_filtro:
        almacenes_qs = almacenes_qs.filter(sucursal_id=sucursal_id_filtro)
    
    almacenes = list(almacenes_qs.values('id', 'nombre'))

    contexto = {
        'page_obj': page_obj, 
        'almacenes_json': almacenes, 
        'clientes': Cliente.objects.filter(empresa=empresa_actual), 
        'productos': Producto.objects.filter(empresa=empresa_actual),
        'sucursales': sucursales_lista,
        'filtros': filtros,
        'perm_ventas': {
            'ver': user_has_sales_permission(request, 'salidas', 'ver'),
            'crear': user_has_sales_permission(request, 'salidas', 'crear'),
            'editar': user_has_sales_permission(request, 'salidas', 'editar'),
            'eliminar': user_has_sales_permission(request, 'salidas', 'eliminar'),
            'aprobar': user_has_sales_permission(request, 'salidas', 'aprobar'),
            'imprimir': user_has_sales_permission(request, 'salidas', 'imprimir'),
        }
    }
    return render(request, 'dashboard_ventas.html', contexto)

@login_required
@transaction.atomic
@require_sales_permission('salidas', 'crear')
def crear_salida_directa(request):
    """Crea una Orden de Salida (Venta) directa sin pedido previo"""
    if request.method != 'POST':
        return redirect('dashboard_ventas')
    
    empresa_actual = get_empresa_actual(request)
    if not empresa_actual:
        messages.error(request, "Empresa no detectada")
        return redirect('dashboard_ventas')

    try:
        cliente_id = request.POST.get('cliente')
        cliente = get_object_or_404(Cliente, id=cliente_id, empresa=empresa_actual)
        
        # Asignar sucursal desde la sesión
        sucursal_obj = None
        sucursal_id = request.session.get('sucursal_id')
        if sucursal_id:
            from preferencias.models import Sucursal
            try:
                sucursal_obj = Sucursal.objects.get(id=sucursal_id, empresa=empresa_actual)
            except Sucursal.DoesNotExist:
                pass

        # 1. Crear la cabecera
        ov = OrdenVenta.objects.create(
            pedido_origen=None,
            cliente=cliente,
            vendedor=request.user,
            empresa=empresa_actual,
            sucursal=sucursal_obj,
            estado='borrador'
        )

        # 2. Crear los detalles
        productos_ids = request.POST.getlist('producto_id[]')
        cantidades = request.POST.getlist('cantidad[]')
        precios = request.POST.getlist('precio_unitario[]')

        if not productos_ids:
            raise ValueError("Debes agregar al menos un artículo a la salida.")

        for i in range(len(productos_ids)):
            prod_id = productos_ids[i]
            producto = get_object_or_404(Producto, id=prod_id, empresa=empresa_actual)
            
            DetalleOrdenVenta.objects.create(
                orden_venta=ov,
                producto=producto,
                cantidad=Decimal(str(cantidades[i])),
                precio_unitario=Decimal(precios[i])
            )

        crear_notificacion(
            empresa=empresa_actual,
            actor=request.user,
            mensaje=f'creó salida directa {ov.folio_display}',
            propietario=request.user
        )

        messages.success(request, f'Orden de Salida OS-{ov.id:04d} creada correctamente.')
    except Exception as e:
        messages.error(request, f'Error al crear salida: {str(e)}')

    return redirect('dashboard_ventas')

@login_required
@transaction.atomic
@require_sales_permission('salidas', 'crear')
def crear_orden_venta(request, pedido_id):
    empresa_actual = get_empresa_actual(request)
    if not empresa_actual:
        messages.error(request, "Empresa no detectada")
        return redirect('dashboard_pedidos')

    pedido = get_object_or_404(Pedido, id=pedido_id, empresa=empresa_actual)
    if pedido.estado not in ['confirmado', 'completo']:
        messages.error(request, 'Solo se pueden generar Órdenes de Venta desde pedidos confirmados.')
        return redirect('dashboard_pedidos')

    # Permitir creación solo si no hay una orden de venta ABIERTA para este pedido
    # (Borrador o Aprobado)
    orden_abierta = OrdenVenta.objects.filter(pedido_origen=pedido, estado__in=['borrador', 'aprobado']).exists()
    if orden_abierta:
        messages.warning(request, 'Este pedido ya tiene una Orden de Salida activa.')
        return redirect('dashboard_ventas')

    lineas_pedido = pedido.detalles.filter(parent_line__isnull=True)
    only_services = lineas_pedido.exists() and all(linea.producto.tipo == 'servicio' for linea in lineas_pedido)

    from django.utils import timezone
    from almacenes.models import Almacen

    if only_services:
        estado_inicial = 'surtido'
        entrega_inicial = 'entregado'
        fecha_surtido_inicial = timezone.now()
        almacen_salida = Almacen.objects.filter(empresa=empresa_actual, sucursal=pedido.sucursal).first()
        if not almacen_salida:
            almacen_salida = Almacen.objects.filter(empresa=empresa_actual).first()
    else:
        estado_inicial = 'borrador'
        entrega_inicial = 'pendiente'
        fecha_surtido_inicial = None
        almacen_salida = None

    ov = OrdenVenta.objects.create(
        pedido_origen=pedido,
        cliente=pedido.cliente,
        vendedor=pedido.vendedor, # Se hereda el vendedor del pedido original
        empresa=empresa_actual,
        sucursal=pedido.sucursal, # Hereda la sucursal del pedido
        estado=estado_inicial,
        estado_entrega=entrega_inicial,
        fecha_surtido=fecha_surtido_inicial,
        almacen=almacen_salida
    )

    for linea in lineas_pedido:
        DetalleOrdenVenta.objects.create(
            orden_venta=ov,
            producto=linea.producto,
            cantidad=linea.cantidad_solicitada,
            precio_unitario=linea.precio_unitario or 0
        )

    # NOTIFICACIÓN
    crear_notificacion(
        empresa=empresa_actual,
        mensaje=f"Se ha generado una Orden de Salida #{ov.id} desde el Pedido #{pedido.id}",
        actor=request.user,
        propietario=pedido.vendedor # El dueño es el vendedor original
    )

    if only_services:
        messages.success(request, f'Orden de Salida #{ov.id} creada y surtida automáticamente al ser únicamente de servicios.')
    else:
        messages.success(request, f'Orden de Salida #{ov.id} creada en estado Borrador.')
    return redirect('dashboard_ventas')

@login_required(login_url='/login/')
@require_sales_permission('salidas', 'crear', json_response=True)
def api_preparar_entrega_pedido(request, pedido_id):
    empresa_actual = get_empresa_actual(request)
    if not empresa_actual:
        return JsonResponse({'success': False, 'error': 'Empresa no encontrada'}, status=400)

    pedido = get_object_or_404(Pedido, id=pedido_id, empresa=empresa_actual)

    almacenes_qs = Almacen.objects.filter(empresa=empresa_actual)
    almacen_defecto = None
    if pedido.sucursal:
        almacen_defecto = almacenes_qs.filter(sucursal=pedido.sucursal).first()
    if not almacen_defecto:
        almacen_defecto = almacenes_qs.first()

    almacen_id_param = request.GET.get('almacen_id')
    if almacen_id_param:
        almacen_seleccionado = almacenes_qs.filter(id=almacen_id_param).first() or almacen_defecto
    else:
        almacen_seleccionado = almacen_defecto

    almacenes_list = [{'id': a.id, 'nombre': a.nombre} for a in almacenes_qs]

    lineas_pedido = pedido.detalles.filter(parent_line__isnull=True).select_related('producto')

    articulos = []
    tiene_trazabilidad = False

    for linea in lineas_pedido:
        cant_pendiente = float(linea.cantidad_solicitada - linea.cantidad_entregada)
        if cant_pendiente <= 0:
            continue

        prod = linea.producto
        if prod.es_descuento_directo_receta:
            req_traz = False
            disponible = float(prod.calcular_stock_disponible_receta())
        else:
            req_traz = (prod.maneja_lote or prod.maneja_serie or prod.maneja_caducidad) and prod.tipo != 'servicio'
            if req_traz:
                tiene_trazabilidad = True

            inv = Inventario.objects.filter(producto=prod, almacen=almacen_seleccionado).first()
            disponible = float(inv.cantidad if inv else 0)

        extras = []
        if req_traz and almacen_seleccionado:
            extras_qs = DetalleRecepcionExtra.objects.filter(
                almacen=almacen_seleccionado,
                almacen__empresa=empresa_actual
            ).filter(
                Q(detalle_recepcion__producto=prod, detalle_recepcion__recepcion__empresa=empresa_actual) |
                Q(producto=prod, producto__empresa=empresa_actual)
            ).order_by('id')

            if getattr(prod, 'maneja_fifo', False):
                extras_qs = extras_qs.order_by('detalle_recepcion__recepcion__fecha', 'fecha_creacion', 'id')
            elif getattr(prod, 'maneja_lifo', False):
                extras_qs = extras_qs.order_by('-detalle_recepcion__recepcion__fecha', '-fecha_creacion', '-id')
            elif getattr(prod, 'maneja_fefo', False):
                extras_qs = extras_qs.order_by(F('fecha_caducidad').asc(nulls_last=True), 'detalle_recepcion__recepcion__fecha', 'fecha_creacion', 'id')

            for e in extras_qs:
                if e.tipo in ['lote', 'caducidad'] and (e.cantidad_lote or 0) <= 0:
                    continue
                extras.append({
                    'id': e.id,
                    'tipo': e.tipo,
                    'lote': e.lote or '',
                    'serie': e.serie or '',
                    'fecha_caducidad': e.fecha_caducidad.strftime('%d/%m/%Y') if e.fecha_caducidad else '',
                    'disponible': float(e.cantidad_lote) if e.tipo in ['lote', 'caducidad'] else 1
                })

        articulos.append({
            'detalle_id': linea.id,
            'producto_id': prod.id,
            'nombre': prod.nombre,
            'clave': prod.clave or '',
            'unidad_medida': prod.get_unidad_medida_display() or prod.unidad_medida or 'Pieza',
            'cantidad': cant_pendiente,
            'disponible': disponible,
            'tipo': prod.tipo,
            'maneja_lote': prod.maneja_lote,
            'maneja_serie': prod.maneja_serie,
            'maneja_caducidad': prod.maneja_caducidad,
            'requiere_trazabilidad': req_traz,
            'extras_disponibles': extras
        })

    return JsonResponse({
        'success': True,
        'pedido_id': pedido.id,
        'folio': f"PED-{pedido.id:04d}",
        'cliente': pedido.cliente.nombre_completo,
        'sucursal': pedido.sucursal.nombre if pedido.sucursal else 'Principal',
        'almacen_id': almacen_seleccionado.id if almacen_seleccionado else None,
        'almacenes': almacenes_list,
        'tiene_trazabilidad': tiene_trazabilidad,
        'saldo_pendiente': float(pedido.saldo_pendiente),
        'pago_estado': pedido.pago_estado,
        'articulos': articulos
    })


def descontar_receta_directa_y_kardex(
    producto,
    cantidad_vendida,
    almacen_defecto,
    empresa_actual,
    usuario,
    referencia,
    sucursal=None,
    liberar_reserva=False
):
    """
    Descuenta directamente del inventario y registra en el Kárdex cada componente
    de la receta de `producto` cuando su switch `requiere_produccion` está apagado.
    """
    from core.models import DetalleReceta
    from decimal import Decimal, ROUND_HALF_UP

    receta = list(DetalleReceta.objects.filter(producto_padre=producto).select_related('componente'))
    if not receta:
        raise ValueError(f'El artículo "{producto.nombre}" no tiene receta configurada para descuento directo.')

    cant_vend = Decimal(str(cantidad_vendida))
    for item_r in receta:
        comp = item_r.componente
        if comp.tipo == 'servicio':
            continue

        cant_necesaria = (Decimal(str(item_r.cantidad or 0)) * cant_vend).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        if cant_necesaria <= 0:
            continue

        invs_candidatos = []
        vistos_alm = set()

        def _agregar_inv(inv_obj):
            if inv_obj and inv_obj.almacen_id not in vistos_alm and inv_obj.cantidad > 0:
                vistos_alm.add(inv_obj.almacen_id)
                invs_candidatos.append(inv_obj)

        if liberar_reserva:
            for i_res in Inventario.objects.filter(
                producto=comp, almacen__empresa=empresa_actual, reservado__gt=0
            ).select_related('almacen').order_by('-reservado'):
                _agregar_inv(i_res)

        if almacen_defecto:
            _agregar_inv(
                Inventario.objects.filter(producto=comp, almacen=almacen_defecto).select_related('almacen').first()
            )

        if sucursal:
            for i_suc in Inventario.objects.filter(
                producto=comp, almacen__empresa=empresa_actual, almacen__sucursal=sucursal, cantidad__gt=0
            ).select_related('almacen').order_by('-cantidad'):
                _agregar_inv(i_suc)

        for i_emp in Inventario.objects.filter(
            producto=comp, almacen__empresa=empresa_actual, cantidad__gt=0
        ).select_related('almacen').order_by('-cantidad'):
            _agregar_inv(i_emp)

        total_disponible_fisico = sum((Decimal(str(i.cantidad)) for i in invs_candidatos), Decimal('0'))
        if total_disponible_fisico < cant_necesaria:
            raise ValueError(
                f'Stock insuficiente del insumo "{comp.nombre}" (receta de "{producto.nombre}"). '
                f'Disponible: {total_disponible_fisico}, Requerido: {cant_necesaria}.'
            )

        pendiente = cant_necesaria
        for inv_comp in invs_candidatos:
            if pendiente <= 0:
                break
            disp_aqui = Decimal(str(inv_comp.cantidad))
            if disp_aqui <= 0:
                continue
            a_descontar = min(disp_aqui, pendiente)

            q_res_entero = 0
            q_res_decimal_extra = Decimal('0')
            if liberar_reserva and inv_comp.reservado > 0:
                real_quitar = min(Decimal(str(inv_comp.reservado)), a_descontar)
                q_res_entero = int(real_quitar)
                q_res_decimal_extra = real_quitar - Decimal(q_res_entero)

            Transaccion.objects.create(
                producto=comp,
                almacen=inv_comp.almacen,
                tipo='produccion',
                cantidad=-a_descontar,
                total=(a_descontar * Decimal(str(comp.precio_costo or 0))).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP),
                empresa=empresa_actual,
                usuario=usuario,
                referencia=f"Consumo Receta ({producto.nombre}) - {referencia}",
                quitar_reserva=q_res_entero,
                estado='recibida'
            )

            if q_res_decimal_extra > 0:
                inv_comp.refresh_from_db()
                inv_comp.reservado = max(Decimal('0'), Decimal(str(inv_comp.reservado)) - q_res_decimal_extra)
                inv_comp.save(update_fields=['reservado'])

            pendiente -= a_descontar


@login_required(login_url='/login/')
def entregar_pedido_directo(request, pedido_id):
    """
    Crea la Orden de Salida para un pedido y en automático la procesa como 'entregado',
    descontando stock y actualizando el estado de entrega a 'Entregado'.
    Permite asociar la trazabilidad (lotes / series / caducidades) enviadas por el modal.
    """
    empresa_actual = get_empresa_actual(request)
    is_ajax = (request.headers.get('X-Requested-With') == 'XMLHttpRequest' or 
               request.content_type == 'application/json' or 
               request.GET.get('format') == 'json')

    if not empresa_actual:
        if is_ajax:
            return JsonResponse({'success': False, 'error': "Empresa no detectada"}, status=400)
        messages.error(request, "Empresa no detectada")
        return redirect('dashboard_pedidos')

    pedido = get_object_or_404(Pedido, id=pedido_id, empresa=empresa_actual)
    if pedido.estado not in ['confirmado', 'completo']:
        err_msg = 'Solo se pueden entregar pedidos confirmados o completos.'
        if is_ajax:
            return JsonResponse({'success': False, 'error': err_msg}, status=400)
        messages.error(request, err_msg)
        return redirect('dashboard_pedidos')

    orden_entregada = OrdenVenta.objects.filter(pedido_origen=pedido, estado_entrega='entregado').exists()
    if orden_entregada:
        err_msg = 'Este pedido ya tiene una Orden de Salida entregada.'
        if is_ajax:
            return JsonResponse({'success': False, 'error': err_msg}, status=400)
        messages.warning(request, err_msg)
        return redirect('dashboard_pedidos')

    almacen_id_post = None
    extras_data_post = {}
    if request.method == 'POST':
        try:
            if request.content_type == 'application/json' and request.body:
                payload = json.loads(request.body)
            elif 'payload' in request.POST:
                payload = json.loads(request.POST.get('payload', '{}'))
            else:
                payload = request.POST
            almacen_id_post = payload.get('almacen_id')
            extras_data_post = payload.get('extras_data', {})
        except Exception:
            pass

    almacen_defecto = None
    if almacen_id_post:
        almacen_defecto = Almacen.objects.filter(id=almacen_id_post, empresa=empresa_actual).first()
    if not almacen_defecto and pedido.sucursal:
        almacen_defecto = Almacen.objects.filter(empresa=empresa_actual, sucursal=pedido.sucursal).first()
    if not almacen_defecto:
        almacen_defecto = Almacen.objects.filter(empresa=empresa_actual).first()

    ov = OrdenVenta.objects.filter(pedido_origen=pedido, estado__in=['borrador', 'aprobado']).first()
    lineas_pedido = pedido.detalles.filter(parent_line__isnull=True).select_related('producto')

    try:
        with transaction.atomic():
            if not ov:
                ov = OrdenVenta.objects.create(
                    pedido_origen=pedido,
                    cliente=pedido.cliente,
                    vendedor=pedido.vendedor,
                    empresa=empresa_actual,
                    sucursal=pedido.sucursal,
                    estado='surtido',
                    estado_entrega='entregado',
                    fecha_surtido=timezone.now(),
                    almacen=almacen_defecto,
                    quien_recibe=pedido.cliente.nombre_completo,
                    direccion_envio=f"{pedido.cliente.calle or ''} {pedido.cliente.numero_ext or ''}".strip()
                )
                for linea in lineas_pedido:
                    DetalleOrdenVenta.objects.create(
                        orden_venta=ov,
                        producto=linea.producto,
                        cantidad=linea.cantidad_solicitada,
                        precio_unitario=linea.precio_unitario or 0
                    )
            else:
                ov.estado = 'surtido'
                ov.estado_entrega = 'entregado'
                ov.fecha_surtido = timezone.now()
                if not ov.almacen:
                    ov.almacen = almacen_defecto
                ov.save()

            # Descontar inventario y registrar transacciones de salida para productos tangibles
            for linea in lineas_pedido:
                cant = linea.cantidad_solicitada - linea.cantidad_entregada
                if cant > 0 and linea.producto.tipo != 'servicio':
                    if linea.producto.es_descuento_directo_receta:
                        descontar_receta_directa_y_kardex(
                            producto=linea.producto,
                            cantidad_vendida=cant,
                            almacen_defecto=almacen_defecto,
                            empresa_actual=empresa_actual,
                            usuario=request.user,
                            referencia=ov.folio_display,
                            sucursal=pedido.sucursal,
                            liberar_reserva=(linea.estado_linea == 'reservado')
                        )
                        if not ov.almacen and almacen_defecto:
                            ov.almacen = almacen_defecto
                            ov.save(update_fields=['almacen'])
                    else:
                        almacen_target = almacen_defecto
                        if not almacen_id_post:
                            inv_res = Inventario.objects.filter(
                                producto=linea.producto,
                                almacen__empresa=empresa_actual,
                                reservado__gt=0
                            ).first()
                            if inv_res:
                                almacen_target = inv_res.almacen
                            elif pedido.sucursal:
                                inv_suc = Inventario.objects.filter(
                                    producto=linea.producto,
                                    almacen__empresa=empresa_actual,
                                    almacen__sucursal=pedido.sucursal,
                                    cantidad__gt=0
                                ).first()
                                if inv_suc:
                                    almacen_target = inv_suc.almacen

                        # Obtener los extras para esta línea
                        raw_extras = extras_data_post.get(str(linea.id)) or extras_data_post.get(str(linea.producto_id)) or []
                        linea_extras = []
                        for it in raw_extras:
                            try:
                                linea_extras.append({
                                    'id': int(it.get('id')),
                                    'qty': float(it.get('qty', 1)),
                                    'tipo': it.get('tipo', ''),
                                    'lote': it.get('lote', ''),
                                    'serie': it.get('serie', '')
                                })
                            except Exception:
                                pass

                        # Validación de trazabilidad
                        req_traz = (linea.producto.maneja_lote or linea.producto.maneja_serie or linea.producto.maneja_caducidad)
                        if req_traz and not linea_extras:
                            if not (getattr(linea.producto, 'maneja_fifo', False) or getattr(linea.producto, 'maneja_lifo', False) or getattr(linea.producto, 'maneja_fefo', False)):
                                raise ValueError(f"El artículo '{linea.producto.nombre}' requiere selección de lote o serie para su entrega.")

                        inv, _ = Inventario.objects.get_or_create(
                            producto=linea.producto,
                            almacen=almacen_target,
                            defaults={'cantidad': Decimal('0'), 'reservado': Decimal('0')}
                        )

                        if inv.cantidad < Decimal(str(cant)):
                            inv.cantidad = Decimal(str(cant))
                            inv.save(update_fields=['cantidad'])

                        reserva_a_quitar = min(Decimal(str(inv.reservado)), Decimal(str(cant))) if linea.estado_linea == 'reservado' else 0

                        Transaccion.objects.create(
                            producto=linea.producto,
                            almacen=almacen_target,
                            tipo='venta',
                            cantidad=cant,
                            total=Decimal(str(cant)) * (linea.precio_unitario or Decimal('0')),
                            empresa=empresa_actual,
                            usuario=request.user,
                            referencia=ov.folio_display,
                            extras_data=linea_extras,
                            quitar_reserva=reserva_a_quitar,
                            estado='recibida'
                        )

                        if not ov.almacen:
                            ov.almacen = almacen_target
                            ov.save(update_fields=['almacen'])

                linea.cantidad_entregada = linea.cantidad_solicitada
                linea.estado_linea = 'completo'
                linea.save()

            pedido.estado = 'completo'
            pedido.save()

            crear_notificacion(
                empresa=empresa_actual,
                mensaje=f"Se entregó directamente el Pedido #{pedido.id} ({ov.folio_display})",
                actor=request.user,
                propietario=pedido.vendedor
            )

        if is_ajax:
            return JsonResponse({'success': True, 'message': f'Pedido #{pedido.id} entregado con éxito.'})
    except Exception as e:
        if is_ajax:
            return JsonResponse({'success': False, 'error': f'Error al entregar pedido: {str(e)}'}, status=400)
        messages.error(request, f'Error al entregar pedido: {str(e)}')

    return redirect('dashboard_pedidos')

@login_required
@require_sales_permission('salidas', 'aprobar')
def cambiar_estado_ov(request, ov_id, nuevo_estado):
    empresa_actual = get_empresa_actual(request)
    ov = get_object_or_404(OrdenVenta, id=ov_id, empresa=empresa_actual)
    if nuevo_estado == 'aprobado' and ov.estado == 'borrador':
        ov.estado = 'aprobado'
        ov.save()

        # NOTIFICACIÓN
        crear_notificacion(
            empresa=empresa_actual,
            mensaje=f"La Orden de Salida #{ov.id} ha sido Aprobada.",
            actor=request.user,
            propietario=ov.vendedor
        )

        messages.success(request, 'Orden de Salida Aprobada. Lista para surtir.')
    return redirect('dashboard_ventas')

@login_required
@require_sales_permission('salidas', 'ver', json_response=True)
def api_preparar_surtido(request, ov_id):
    empresa_actual = get_empresa_actual(request)
    ov = get_object_or_404(OrdenVenta, id=ov_id, empresa=empresa_actual)

    if ov.estado not in ['borrador', 'aprobado', 'surtido', 'cancelado']:
        return JsonResponse({'success': False, 'error': 'Estado inválido para ver detalles.'})

    almacen_id_req = request.GET.get('almacen_id')
    
    # --- RESTRICCIÓN: Solo almacenes de la sucursal de la orden ---
    almacenes_disponibles = Almacen.objects.filter(empresa=empresa_actual)
    if ov.sucursal:
        almacenes_disponibles = almacenes_disponibles.filter(sucursal=ov.sucursal)
    
    # Asegurar que almacen_final_id sea un ID numérico válido
    try:
        if almacen_id_req:
            almacen_final_id = int(almacen_id_req)
        elif ov.almacen_id:
            almacen_final_id = ov.almacen_id
        else:
            almacen_final_id = None
    except (ValueError, TypeError):
        almacen_final_id = None
    
    # Si el almacén pre-seleccionado no es de la sucursal (o no hay), tomar el primero disponible
    if almacen_final_id:
        if not almacenes_disponibles.filter(id=almacen_final_id).exists():
            almacen_final_id = almacenes_disponibles.first().id if almacenes_disponibles.exists() else None
    else:
        almacen_final_id = almacenes_disponibles.first().id if almacenes_disponibles.exists() else None

    cliente = ov.cliente
    pedido_origen = ov.pedido_origen
    
    razon_social = cliente.razon_social if cliente.razon_social else ""
    nombre_completo = f"{cliente.nombre} {cliente.apellidos}" if not razon_social else ""
    correo_cliente = getattr(cliente, 'email', '')
    telefono_cliente = getattr(cliente, 'telefono', '')
    
    dir_parts = []
    if cliente.calle: dir_parts.append(cliente.calle)
    if cliente.numero_ext: dir_parts.append(f"#{cliente.numero_ext}")
    if cliente.numero_int: dir_parts.append(f"Int {cliente.numero_int}")
    if cliente.colonia: dir_parts.append(cliente.colonia)
    if cliente.cp: dir_parts.append(f"CP {cliente.cp}")
    if cliente.estado_dir: dir_parts.append(cliente.estado_dir)
    direccion_completa = ", ".join(dir_parts)

    contacto_nombre, contacto_correo, contacto_telefono = "", "", ""
    if pedido_origen and pedido_origen.cotizacion_origen_id:
        try:
            from cotizaciones.models import Cotizacion
            cot = Cotizacion.objects.get(id=pedido_origen.cotizacion_origen_id, empresa=empresa_actual)
            if cot.contacto:
                contacto_nombre = cot.contacto.nombre_completo
                contacto_correo = cot.contacto.correo_1 or cot.contacto.correo_2 or ""
                contacto_telefono = cot.contacto.telefono_1 or cot.contacto.telefono_2 or ""
        except: pass

    envio_parts = []
    if getattr(cliente, 'envio_calle', ''): envio_parts.append(cliente.envio_calle)
    if getattr(cliente, 'envio_numero_ext', ''): envio_parts.append(f"#{cliente.envio_numero_ext}")
    if getattr(cliente, 'envio_numero_int', ''): envio_parts.append(f"Int {cliente.envio_numero_int}")
    if getattr(cliente, 'envio_colonia', ''): envio_parts.append(cliente.envio_colonia)
    if getattr(cliente, 'envio_cp', ''): envio_parts.append(f"CP {cliente.envio_cp}")
    if getattr(cliente, 'envio_estado', ''): envio_parts.append(cliente.envio_estado)
    direccion_cliente_envio = ", ".join(envio_parts)

    final_quien_recibe = ov.quien_recibe or getattr(cliente, 'envio_quien_recibe', '') or cliente.nombre
    final_telefono = ov.telefono_recibe or getattr(cliente, 'envio_telefono', '') or contacto_telefono or telefono_cliente
    final_correo = ov.contacto_envio or getattr(cliente, 'envio_correo', '') or contacto_correo or correo_cliente
    final_notas = ov.notas_envio or getattr(cliente, 'envio_notas', '')

    detalles_data = []
    detalles_data = []
    for det in ov.detalles.all():
        extras_disponibles = []
        if (det.producto.maneja_lote or det.producto.maneja_serie or det.producto.maneja_caducidad) and almacen_final_id:
            # Filtro directo por producto_id y por el almacén específico (usando IDs numéricos)
            extras_qs = DetalleRecepcionExtra.objects.filter(
                almacen_id=almacen_final_id, 
                producto_id=det.producto_id
            ).filter(Q(cantidad_lote__gt=0) | Q(tipo='serie'))

            if getattr(det.producto, 'maneja_fifo', False):
                extras_qs = extras_qs.order_by('detalle_recepcion__recepcion__fecha', 'fecha_creacion', 'id')
            elif getattr(det.producto, 'maneja_lifo', False):
                extras_qs = extras_qs.order_by('-detalle_recepcion__recepcion__fecha', '-fecha_creacion', '-id')
            elif getattr(det.producto, 'maneja_fefo', False):
                extras_qs = extras_qs.order_by(F('fecha_caducidad').asc(nulls_last=True), 'detalle_recepcion__recepcion__fecha', 'fecha_creacion', 'id')
            
            for extra in extras_qs:
                # Doble validación de stock para lotes
                if extra.tipo in ['lote', 'caducidad'] and extra.cantidad_lote <= 0: continue
                extras_disponibles.append({
                    'id': extra.id, 
                    'tipo': extra.tipo, 
                    'lote': extra.lote, 
                    'serie': extra.serie, 
                    'cantidad': extra.cantidad_lote if extra.tipo in ['lote', 'caducidad'] else 1
                })

        u_medida = det.producto.get_unidad_medida_display() or det.producto.unidad_medida or 'Pz'
        detalles_data.append({
            'id': det.id, 
            'producto_id': det.producto.id, 
            'producto_nombre': det.producto.nombre,
            'unidad_medida': u_medida,
            'cantidad': det.cantidad, 
            'precio': float(det.precio_unitario),
            'iva_porcentaje': float(det.producto.iva or 0),
            'subtotal': float(det.subtotal),
            'iva_monto': float(det.iva_monto),
            'total': float(det.total),
            'maneja_lote': det.producto.maneja_lote, 
            'maneja_serie': det.producto.maneja_serie, 
            'extras': extras_disponibles
        })

    return JsonResponse({
        'success': True, 'id': ov.id, 'almacen_id': almacen_final_id,
        'almacenes_validos': list(almacenes_disponibles.values('id', 'nombre')),
        'folio_display': ov.folio_display,
        'estado': ov.estado,
        'estado_display': ov.get_estado_display(),
        'cliente_razon': razon_social, 'cliente_nombre': nombre_completo, 'cliente_correo': correo_cliente, 'cliente_telefono': telefono_cliente, 'cliente_direccion': direccion_completa,
        'contacto_nombre': contacto_nombre, 'contacto_correo': contacto_correo, 'contacto_telefono': contacto_telefono,
        'direccion_envio': ov.direccion_envio or direccion_cliente_envio,
        'quien_recibe': final_quien_recibe, 'telefono_recibe': final_telefono, 'email': final_correo, 'guia': ov.guia or '', 'notas_envio': final_notas,
        'detalles': detalles_data, 
        'subtotal_total': float(ov.calcular_subtotal),
        'iva_total': float(ov.calcular_iva),
        'total': float(ov.calcular_total)
    })

@login_required
@require_sales_permission('salidas', 'imprimir')
def imprimir_salida(request, pk):
    """Genera la vista para impresión de orden de salida (PDF)"""
    empresa_actual = get_empresa_actual(request)
    orden = get_object_or_404(OrdenVenta, id=pk, empresa=empresa_actual)

    # Limpiar nombre del vendedor
    vendedor_nombre = orden.vendedor.get_full_name()
    if not vendedor_nombre:
        vendedor_nombre = orden.vendedor.username.split('@')[0]

    context = {
        'orden': orden,
        'empresa': empresa_actual,
        'vendedor_nombre': vendedor_nombre,
    }
    return render(request, 'ventas/imprimir_salida.html', context)

@login_required
@require_sales_permission('salidas', 'surtir_orden', json_response=True)
def ejecutar_surtido(request, ov_id):
    if request.method != 'POST': return JsonResponse({'success': False, 'error': 'Método no permitido'})
    try:
        with transaction.atomic():
            empresa_actual = get_empresa_actual(request)
            ov = get_object_or_404(OrdenVenta, id=ov_id, empresa=empresa_actual)

            if ov.estado in ['surtido', 'cancelado']:
                return JsonResponse({'success': False, 'error': f'Esta orden no puede ser surtida porque su estado actual es {ov.get_estado_display().lower()}.'})

            almacen_id = request.POST.get('almacen_id')
            if not almacen_id: raise ValueError("Debes seleccionar un almacén de salida.")

            # --- RESTRICCIÓN: Solo almacenes de la sucursal de la orden ---
            almacen = get_object_or_404(Almacen, id=almacen_id, empresa=empresa_actual, sucursal=ov.sucursal)

            ov.almacen = almacen
            ov.direccion_envio, ov.quien_recibe = request.POST.get('direccion'), request.POST.get('quien_recibe')
            ov.telefono_recibe, ov.guia, ov.notas_envio = request.POST.get('telefono_recibe'), request.POST.get('guia'), request.POST.get('notas')
            ov.fecha_surtido = timezone.now()

            # 1. Preparar Orden Hija (Backorder) si es necesario
            orden_hija = None
            detalles_actuales = list(ov.detalles.all())

            for det in detalles_actuales:
                producto = det.producto
                cant_solicitada = det.cantidad
                cant_a_entregar = Decimal(str(request.POST.get(f'cantidad_entregar_{det.id}', cant_solicitada)))

                if cant_a_entregar < 0: raise ValueError(f"Cantidad inválida para {producto.nombre}")
                if cant_a_entregar > cant_solicitada: raise ValueError(f"No puedes entregar más de lo solicitado ({cant_solicitada}) para {producto.nombre}")

                # Lógica de Partición: Si queda pendiente
                if cant_a_entregar < cant_solicitada:
                    if not orden_hija:
                        # Crear la cabecera de la hija una sola vez
                        parent = ov.parent_orden if ov.parent_orden else ov
                        nueva_secuencia = parent.hijas.count() + 1

                        orden_hija = OrdenVenta.objects.create(
                            pedido_origen=ov.pedido_origen,
                            cliente=ov.cliente,
                            vendedor=ov.vendedor,
                            empresa=ov.empresa,
                            sucursal=ov.sucursal, # <--- HEREDAR SUCURSAL
                            estado='aprobado', # Lista para surtir el resto
                            parent_orden=parent,
                            secuencia=nueva_secuencia,
                            direccion_envio=ov.direccion_envio,
                            contacto_envio=ov.contacto_envio,
                            notas_envio=ov.notas_envio,
                            quien_recibe=ov.quien_recibe,
                            telefono_recibe=ov.telefono_recibe
                        )

                    # Crear detalle en la hija con el pendiente
                    DetalleOrdenVenta.objects.create(
                        orden_venta=orden_hija,
                        producto=producto,
                        cantidad=cant_solicitada - cant_a_entregar,
                        precio_unitario=det.precio_unitario or 0
                    )

                    # Ajustar la orden actual con lo que realmente se entrega
                    det.cantidad = cant_a_entregar
                    det.save()

                # 2. Procesar Salida de Almacén (Solo si se entrega algo)
                if cant_a_entregar > 0 and producto.tipo != 'servicio':
                    if producto.es_descuento_directo_receta:
                        lib_res = False
                        if ov.pedido_origen:
                            lib_res = ov.pedido_origen.detalles.filter(producto=producto, estado_linea='reservado').exists()
                        descontar_receta_directa_y_kardex(
                            producto=producto,
                            cantidad_vendida=cant_a_entregar,
                            almacen_defecto=almacen,
                            empresa_actual=empresa_actual,
                            usuario=request.user,
                            referencia=ov.folio_display,
                            sucursal=ov.sucursal,
                            liberar_reserva=lib_res
                        )
                    else:
                        extra_ids = request.POST.getlist(f'extra_id_{det.id}[]')
                        
                        # Preparar datos de trazabilidad (Lotes/Series)
                        extras_data = []
                        if extra_ids:
                            piezas_pendientes = cant_a_entregar
                            for eid in extra_ids:
                                if piezas_pendientes <= 0: break
                                
                                extra_obj = DetalleRecepcionExtra.objects.get(id=eid, almacen=almacen)
                                qty_descontar = 0
                                
                                if extra_obj.tipo == 'serie':
                                    qty_descontar = 1
                                else:
                                    qty_manual = request.POST.get(f'extra_qty_{det.id}_{eid}')
                                    if qty_manual:
                                        qty_descontar = int(qty_manual)
                                    else:
                                        qty_descontar = min(piezas_pendientes, extra_obj.cantidad_lote)
                                
                                if qty_descontar > 0:
                                    extras_data.append({'id': eid, 'qty': qty_descontar})
                                    piezas_pendientes -= qty_descontar

                        # Calcular cuánta reserva liberar (solo si proviene de un pedido con partida reservada)
                        reserva_a_quitar = 0
                        if ov.pedido_origen:
                            det_ped_res = ov.pedido_origen.detalles.filter(producto=producto, estado_linea='reservado').first()
                            if det_ped_res:
                                reserva_a_quitar = cant_a_entregar

                        # USAR MÉTODO CENTRALIZADO (Vía Transacción para log centralizado)
                        Transaccion.objects.create(
                            producto=producto,
                            almacen=almacen,
                            tipo='venta',
                            cantidad=cant_a_entregar,
                            total=Decimal(cant_a_entregar) * (det.precio_unitario or 0),
                            empresa=empresa_actual,
                            usuario=request.user,
                            referencia=ov.folio_display,
                            extras_data=extras_data,
                            quitar_reserva=reserva_a_quitar,
                            estado='recibida' # Marcamos como procesada
                        )

                    # --- PUNTO B: Sincronización con Pedido Original ---
                    if ov.pedido_origen:
                        # Buscar la partida correspondiente en el pedido original
                        # (Suponiendo que el producto es la llave, o se podría mejorar con un link directo)
                        detalle_pedido = ov.pedido_origen.detalles.filter(producto=producto).first()
                        if detalle_pedido:
                            detalle_pedido.cantidad_entregada += cant_a_entregar
                            # Actualizar estado de la línea
                            if detalle_pedido.cantidad_entregada >= detalle_pedido.cantidad_solicitada:
                                detalle_pedido.estado_linea = 'completo'
                            else:
                                detalle_pedido.estado_linea = 'parcial'
                            detalle_pedido.save()

                # Si se entregó 0 y no se ha creado hija, hay que forzar creación de hija para no perder la partida
                elif cant_a_entregar == 0 and not orden_hija:
                    # (Mismo bloque de creación de hija que arriba)
                    parent = ov.parent_orden if ov.parent_orden else ov
                    nueva_secuencia = parent.hijas.count() + 1
                    orden_hija = OrdenVenta.objects.create(
                        pedido_origen=ov.pedido_origen, cliente=ov.cliente, vendedor=ov.vendedor,
                        empresa=ov.empresa, sucursal=ov.sucursal, # <--- HEREDAR SUCURSAL
                        estado='aprobado', parent_orden=parent, secuencia=nueva_secuencia,
                        direccion_envio=ov.direccion_envio, contacto_envio=ov.contacto_envio
                    )
                    DetalleOrdenVenta.objects.create(
                        orden_venta=orden_hija, producto=producto, cantidad=cant_solicitada, precio_unitario=det.precio_unitario or 0
                    )
                    det.delete() # Se movió completa a la hija

            # --- FINALIZAR PROCESO DE SURTIDO ---
            ov.estado = 'surtido'
            ov.estado_entrega = 'listo'
            ov.save()

            # Actualizar estado global del pedido si aplica
            if ov.pedido_origen:
                p_madre = ov.pedido_origen
                total_solicitado = p_madre.detalles.aggregate(total=Sum('cantidad_solicitada'))['total'] or 0
                total_entregado = p_madre.detalles.aggregate(total=Sum('cantidad_entregada'))['total'] or 0
                
                if total_entregado >= total_solicitado:
                    p_madre.estado = 'completo'
                else:
                    # Si ya se entregó algo pero no todo, lo mantenemos en confirmado (o podrías usar un estado 'parcial')
                    p_madre.estado = 'confirmado'
                p_madre.save()

            crear_notificacion(
                empresa=empresa_actual,
                actor=request.user,
                mensaje=f'surtió la orden {ov.folio_display}',
                propietario=ov.vendedor
            )

            # Solo actualizar pedido si NO hay más órdenes pendientes para este pedido
            if ov.pedido_origen:
                ordenes_pendientes = OrdenVenta.objects.filter(pedido_origen=ov.pedido_origen).exclude(estado__in=['surtido', 'cancelado']).count()
                if ordenes_pendientes == 0:
                    pedido = ov.pedido_origen
                    pedido.estado = 'completo'
                    pedido.save()

            msg = f'Orden {ov.folio_display} surtida correctamente.'
            if orden_hija:
                msg += f' Se creó la orden pendiente {orden_hija.folio_display}.'

            return JsonResponse({'success': True, 'message': msg})

    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)})

@login_required
@require_sales_permission('salidas', 'actualizar_entrega')
def actualizar_estado_entrega(request, ov_id):
    if request.method != 'POST':
        return redirect('dashboard_ventas')
    
    empresa_actual = get_empresa_actual(request)
    ov = get_object_or_404(OrdenVenta, id=ov_id, empresa=empresa_actual)
    nuevo_estado = request.POST.get('nuevo_estado')
    
    if nuevo_estado in ['transito', 'entregado']:
        ov.estado_entrega = nuevo_estado
        ov.save()
        
        crear_notificacion(
            empresa=empresa_actual,
            actor=request.user,
            mensaje=f'marcó como {ov.get_estado_entrega_display()} la orden {ov.folio_display}',
            propietario=ov.vendedor
        )
        
        messages.success(request, f"Estado de entrega actualizado a {ov.get_estado_entrega_display()}.")
    
    return redirect('dashboard_ventas')

# --- PUNTO DE VENTA (POS) ---

@login_required
def punto_de_venta(request):
    from preferencias.permissions import user_has_sales_permission
    if not user_has_sales_permission(request, 'punto_de_venta', 'ver'):
        return render(request, 'error_sin_empresa.html', status=403)

    empresa_actual = get_empresa_actual(request)
    if not empresa_actual:
        return render(request, 'error_sin_empresa.html', status=403)

    sucursal_id = request.session.get('sucursal_id')
    from preferencias.models import Sucursal
    sucursal = None
    if sucursal_id:
        try:
            sucursal = Sucursal.objects.get(id=sucursal_id, empresa=empresa_actual)
        except Sucursal.DoesNotExist:
            pass

    if not sucursal:
        sucursal = Sucursal.objects.filter(empresa=empresa_actual).first()

    if not sucursal:
        messages.warning(request, "Debes configurar al menos una sucursal en Preferencias antes de usar el Punto de Venta.")
        return redirect('dashboard_ventas')

    cliente_defecto = sucursal.cliente_defecto

    from core.models import Producto
    from almacenes.models import Inventario, Almacen
    
    almacen = Almacen.objects.filter(empresa=empresa_actual, sucursal=sucursal).first()
    from categorias.models import ListaPrecioCosto
    listas_precio_globales = ListaPrecioCosto.objects.filter(empresa=empresa_actual, tipo='precio', activo=True)
    nombres_listas_inactivas = {
        (n or '').strip().lower()
        for n in ListaPrecioCosto.objects.filter(empresa=empresa_actual, tipo='precio', activo=False).values_list('nombre', flat=True)
    }

    lista_activa_nombre = ""
    for lista in listas_precio_globales:
        if lista.esta_activa_ahora():
            lista_activa_nombre = lista.nombre
            break

    productos_data = []
    productos = Producto.objects.filter(empresa=empresa_actual, estado='activo', mostrar_en_pos=True).order_by('nombre')
    
    for prod in productos:
        stock = 0
        if prod.tipo != 'servicio' and almacen:
            inv = Inventario.objects.filter(almacen=almacen, producto=prod).first()
            physical_stock = (inv.cantidad - inv.reservado) if inv else 0

            from core.models import DetalleReceta
            receta = DetalleReceta.objects.filter(producto_padre=prod)
            if receta.exists():
                import math
                max_posible = None
                for r in receta:
                    if r.componente.tipo != 'servicio':
                        inv_comp = Inventario.objects.filter(almacen=almacen, producto=r.componente).first()
                        stock_disp_comp = (inv_comp.cantidad - inv_comp.reservado) if inv_comp else 0
                        if r.cantidad > 0:
                            posibles_con_este = float(stock_disp_comp) / float(r.cantidad)
                            if max_posible is None or posibles_con_este < max_posible:
                                max_posible = posibles_con_este
                        else:
                            posibles_con_este = 0.0
                            if max_posible is None or posibles_con_este < max_posible:
                                max_posible = posibles_con_este
                
                stock = physical_stock + (math.floor(max_posible) if max_posible is not None else 0)
            else:
                stock = physical_stock
        
        import math
        precio_redondeado = math.ceil(float(prod.precio_venta or 0))
        
        # Obtener y normalizar precios específicos del producto
        precios_articulo = prod.precios_lista or []
        nombres_precios_articulo = set()
        precios_completos = []
        
        for item in precios_articulo:
            if isinstance(item, dict) and 'nombre' in item and 'monto' in item:
                nombre_norm = str(item['nombre']).strip().lower()
                if nombre_norm in nombres_listas_inactivas:
                    continue
                try:
                    precios_completos.append({
                        'nombre': item['nombre'],
                        'monto': float(item['monto'])
                    })
                    nombres_precios_articulo.add(item['nombre'])
                except (ValueError, TypeError):
                    continue

        # Calcular e integrar precios provenientes de listas globales si no están sobreescritos
        base_venta = float(prod.precio_venta or 0)
        for lista in listas_precio_globales:
            if lista.nombre not in nombres_precios_articulo:
                porc = float(lista.porcentaje_extra or 0)
                monto_fijo = float(lista.monto_extra or 0)
                monto_calculado = base_venta + (base_venta * (porc / 100.0)) + monto_fijo
                precios_completos.append({
                    'nombre': lista.nombre,
                    'monto': float(monto_calculado)
                })

        mods_data = []
        if prod.permitir_modificadores:
            for m in prod.modificadores.all().select_related('producto_modificador'):
                mods_data.append({
                    'id': m.id,
                    'producto_modificador_id': m.producto_modificador.id,
                    'nombre': m.producto_modificador.nombre,
                    'permite_extra': m.permite_extra,
                    'permite_sin': m.permite_sin,
                    'precio_extra': float(m.precio_extra),
                    'cantidad_modificadora': float(m.cantidad_modificadora)
                })

        # Conversiones de unidad (Presentaciones de Stock)
        convs_data = []
        conversion_barcodes = []
        for c in prod.conversiones.filter(activo=True):
            convs_data.append({
                'id': c.id,
                'unidad_destino': c.unidad_destino_nombre if hasattr(c, 'unidad_destino_nombre') else c.unidad_destino,
                'unidad_destino_sat': c.unidad_destino,
                'factor_equivalencia': float(c.factor_equivalencia),
                'precio_venta': float(c.precio_efectivo),
                'codigo_barras': c.codigo_barras or ''
            })
            if c.codigo_barras:
                conversion_barcodes.append(c.codigo_barras)

        all_barcodes = list(prod.barcodes.values_list('codigo', flat=True)) + conversion_barcodes

        import json
        productos_data.append({
            'id': prod.id,
            'nombre': prod.nombre,
            'descripcion': (prod.descripcion or '').strip(),
            'sku': prod.clave or '',
            'tipo': prod.tipo,
            'categoria': prod.categoria or '',
            'subcategoria': prod.subcategoria or '',
            'precio_venta': float(precio_redondeado),
            'iva': float(prod.iva or 0),
            'stock': stock,
            'unidad_medida': prod.get_unidad_medida_display() or prod.unidad_medida or 'Pz',
            'imagen_url': prod.imagen.url if prod.imagen else '',
            'precios_lista_json': json.dumps(precios_completos),
            'modificadores_json': json.dumps(mods_data),
            'conversiones_json': json.dumps(convs_data),
            'barcodes_json': json.dumps(all_barcodes)
        })

    from tesoreria.models import CajaBanco
    cajas_bancos = CajaBanco.objects.filter(empresa=empresa_actual, activo=True)

    from clientes.models import Cliente
    clientes = Cliente.objects.filter(empresa=empresa_actual, estado='activo').order_by('razon_social', 'nombre')

    categorias_unicas = Producto.objects.filter(empresa=empresa_actual, estado='activo', mostrar_en_pos=True).exclude(categoria__isnull=True).exclude(categoria='').values_list('categoria', flat=True).distinct().order_by('categoria')
    subcategorias_unicas = Producto.objects.filter(empresa=empresa_actual, estado='activo', mostrar_en_pos=True).exclude(subcategoria__isnull=True).exclude(subcategoria='').values_list('subcategoria', flat=True).distinct().order_by('subcategoria')

    from ventas.models import CajaPOS, SesionCajaPOS
    # Verificar sesión activa en base de datos
    sesion_activa = SesionCajaPOS.objects.filter(usuario=request.user, estado='abierta').first()
    if sesion_activa:
        request.session['sesion_caja_id'] = sesion_activa.id
    else:
        if 'sesion_caja_id' in request.session:
            del request.session['sesion_caja_id']

    # Cajas habilitadas (abiertas por administración) y asignadas a este usuario
    cajas_disponibles = CajaPOS.objects.filter(empresa=empresa_actual, sucursal=sucursal, estado='abierta', usuario_asignado=request.user)

    if not sesion_activa:
        request.session.pop('pos_bloqueado', None)

    from proveedores.models import Proveedor
    from pedidos.models import Pedido
    proveedores_pos = Proveedor.objects.filter(empresa=empresa_actual, estado='activo').order_by('razon_social')
    if sesion_activa:
        ultimas_ventas = Pedido.objects.filter(
            empresa=empresa_actual,
            sesion_caja=sesion_activa
        ).exclude(estado='cancelado').order_by('-fecha_creacion')[:10]
    else:
        ultimas_ventas = Pedido.objects.none()

    contexto = {
        'empresa': empresa_actual,
        'sucursal': sucursal,
        'almacen': almacen,
        'cliente_defecto': cliente_defecto,
        'productos': productos_data,
        'cajas_bancos': cajas_bancos,
        'clientes': clientes,
        'proveedores': proveedores_pos,
        'ultimas_ventas': ultimas_ventas,
        'categorias': list(categorias_unicas),
        'subcategorias': list(subcategorias_unicas),
        'sesion_activa': sesion_activa,
        'cajas_disponibles': cajas_disponibles,
        'lista_activa_nombre': lista_activa_nombre,
        'pos_bloqueado': bool(request.session.get('pos_bloqueado', False)),
        'section': 'pos',
    }
    return render(request, 'ventas/punto_de_venta.html', contexto)


@login_required
def detalle_venta_pos_ajax(request, pedido_id):
    from preferencias.permissions import user_has_sales_permission
    if not (user_has_sales_permission(request, 'punto_de_venta', 'ver') or user_has_sales_permission(request, 'pedidos', 'ver')):
        return JsonResponse({'error': 'No tienes permisos para consultar este ticket.'}, status=403)
    try:
        from pedidos.models import Pedido
        empresa_actual = get_empresa_actual(request)
        pedido = get_object_or_404(Pedido, id=pedido_id, empresa=empresa_actual)

        data = {
            'folio': f"PED-{pedido.id:04d}",
            'cliente_nombre': pedido.cliente.razon_social or f"{pedido.cliente.nombre} {pedido.cliente.apellidos}",
            'cliente_tel': pedido.cliente.telefono or '--',
            'cliente_email': pedido.cliente.email or '--',
            'contacto_nombre': pedido.contacto.nombre_completo if pedido.contacto else 'Sin contacto',
            'contacto_tel': pedido.contacto.telefono_1 if pedido.contacto else '--',
            'contacto_email': pedido.contacto.correo_1 if pedido.contacto else '--',
            'fecha': pedido.fecha_creacion.strftime('%d/%m/%Y %H:%M'),
            'cotizacion_folio': f"COT-{pedido.cotizacion_origen_id:04d}" if pedido.cotizacion_origen_id else '--',
            'detalles': []
        }

        for det in pedido.detalles.all():
            u_med = det.producto.get_unidad_medida_display() or det.producto.unidad_medida or 'Pz'
            if det.modificadores_json:
                try:
                    m_data = json.loads(det.modificadores_json)
                    if isinstance(m_data, dict) and m_data.get('unidad_medida'):
                        u_med = m_data['unidad_medida']
                except Exception:
                    pass
            data['detalles'].append({
                'id': det.id,
                'producto': det.producto.nombre,
                'solicitado': det.cantidad_solicitada,
                'unidad_medida': u_med,
                'precio': str(det.precio_unitario),
                'subtotal': str(det.subtotal),
                'iva_monto': str(det.iva_monto),
                'total': str(det.total),
                'estado': det.get_estado_linea_display()
            })

        data['subtotal_total'] = str(pedido.calcular_subtotal)
        data['iva_total'] = str(pedido.calcular_iva)
        data['gran_total'] = str(pedido.calcular_total)
        return JsonResponse(data)
    except Exception as e:
        return JsonResponse({'error': str(e)}, status=500)


@login_required
@require_POST
def registrar_retiro_pos_ajax(request):
    if request.session.get('pos_bloqueado'):
        return JsonResponse({'success': False, 'error': 'El Punto de Venta está bloqueado. Desbloquéalo primero.'})
    from preferencias.permissions import user_has_sales_permission
    if not (user_has_sales_permission(request, 'punto_de_venta', 'ver') or user_has_sales_permission(request, 'punto_de_venta', 'crear')):
        return JsonResponse({'success': False, 'error': 'No tienes permisos en el Punto de Venta.'}, status=403)

    empresa_actual = get_empresa_actual(request)
    if not empresa_actual:
        return JsonResponse({'success': False, 'error': 'Empresa no detectada.'})

    from ventas.models import SesionCajaPOS
    sesion_id = request.session.get('sesion_caja_id')
    sesion = None
    if sesion_id:
        sesion = SesionCajaPOS.objects.filter(id=sesion_id, usuario=request.user, estado='abierta').first()
    if not sesion:
        sesion = SesionCajaPOS.objects.filter(usuario=request.user, estado='abierta').first()
    if not sesion:
        return JsonResponse({'success': False, 'error': 'No tienes una sesión de caja activa para realizar retiros.'})

    import json
    from decimal import Decimal
    from django.db import transaction
    from django.db.models import Sum
    from django.utils import timezone
    from tesoreria.models import PagoPedido, Egreso
    from proveedores.models import Proveedor

    try:
        data = json.loads(request.body.decode('utf-8')) if request.body else request.POST
    except Exception:
        data = request.POST

    try:
        monto = Decimal(str(data.get('monto', '0') or '0')).quantize(Decimal('0.01'))
    except Exception:
        return JsonResponse({'success': False, 'error': 'El monto ingresado no es válido.'})

    if monto <= Decimal('0.00'):
        return JsonResponse({'success': False, 'error': 'El monto a retirar debe ser mayor a $0.00.'})

    descripcion = str(data.get('descripcion', '') or '').strip()
    if not descripcion:
        return JsonResponse({'success': False, 'error': 'Debes escribir una descripción o motivo para el retiro.'})

    proveedor_id = data.get('proveedor_id')
    proveedor_obj = None
    if proveedor_id:
        proveedor_obj = Proveedor.objects.filter(id=proveedor_id, empresa=empresa_actual).first()
        if not proveedor_obj:
            return JsonResponse({'success': False, 'error': 'El proveedor seleccionado no es válido.'})

    try:
        with transaction.atomic():
            pagos = PagoPedido.objects.filter(pedido__sesion_caja=sesion, estado='aplicado')
            ventas_efectivo = pagos.filter(forma_pago='efectivo').aggregate(Sum('monto_mxn'))['monto_mxn__sum'] or Decimal('0.00')
            retiros_previos = Egreso.objects.filter(sesion_caja=sesion, estado='aplicado').aggregate(Sum('monto_mxn'))['monto_mxn__sum'] or Decimal('0.00')
            efectivo_disponible = sesion.monto_inicial + ventas_efectivo - retiros_previos

            if monto > efectivo_disponible:
                return JsonResponse({
                    'success': False,
                    'error': f'El monto a retirar (${monto:,.2f}) supera el efectivo disponible en caja (${efectivo_disponible:,.2f}).'
                })

            caja_efectivo = sesion.caja_pos.caja_efectivo
            if not caja_efectivo:
                return JsonResponse({'success': False, 'error': 'La Caja POS no tiene configurada una Caja de Efectivo en Tesorería.'})

            if proveedor_obj:
                concepto_egreso = f"Retiro POS - Pago a {proveedor_obj.razon_social}: {descripcion}"
            else:
                concepto_egreso = f"Retiro POS: {descripcion}"

            egreso = Egreso.objects.create(
                empresa=empresa_actual,
                fecha=timezone.now().date(),
                concepto=concepto_egreso[:255],
                monto=monto,
                moneda=caja_efectivo.moneda,
                tipo_cambio=Decimal('1.0000'),
                monto_mxn=monto,
                forma_pago='efectivo',
                caja_banco=caja_efectivo,
                referencia=f"Retiro Caja {sesion.caja_pos.nombre} (Turno #{sesion.id})",
                sesion_caja=sesion,
                proveedor=proveedor_obj,
                estado='aplicado',
                sucursal=sesion.caja_pos.sucursal
            )

            nuevo_disponible = efectivo_disponible - monto
            return JsonResponse({
                'success': True,
                'message': f'Retiro por ${monto:,.2f} registrado correctamente como Egreso EGR-{egreso.id:05d}.',
                'efectivo_disponible': float(nuevo_disponible)
            })
    except Exception as e:
        return JsonResponse({'success': False, 'error': f'Error al registrar el retiro: {str(e)}'})


@login_required
@require_POST
def bloquear_pos_ajax(request):
    request.session['pos_bloqueado'] = True
    return JsonResponse({'success': True})


@login_required
@require_POST
def desbloquear_pos_ajax(request):
    import json
    password = request.POST.get('password', '')
    if not password and request.body:
        try:
            data = json.loads(request.body.decode('utf-8'))
            password = data.get('password', '')
        except Exception:
            pass
    if not password:
        return JsonResponse({'success': False, 'error': 'Por favor ingresa tu contraseña.'})
    if request.user.check_password(password):
        request.session['pos_bloqueado'] = False
        request.session.modified = True
        return JsonResponse({'success': True})
    return JsonResponse({'success': False, 'error': 'Contraseña incorrecta. Intenta nuevamente.'})


@login_required
@require_POST
def crear_venta_pos_ajax(request):
    if request.session.get('pos_bloqueado'):
        return JsonResponse({'success': False, 'error': 'El Punto de Venta está bloqueado. Desbloquéalo con tu contraseña para continuar.'})
    from preferencias.permissions import user_has_sales_permission
    if not user_has_sales_permission(request, 'punto_de_venta', 'crear'):
        return JsonResponse({'success': False, 'error': 'No tienes permisos para realizar ventas.'})

    empresa_actual = get_empresa_actual(request)
    if not empresa_actual:
        return JsonResponse({'success': False, 'error': 'Empresa no encontrada.'})

    from ventas.models import SesionCajaPOS
    sesion_id = request.session.get('sesion_caja_id')
    sesion = None
    if sesion_id:
        sesion = SesionCajaPOS.objects.filter(id=sesion_id, usuario=request.user, estado='abierta').first()
    if not sesion:
        sesion = SesionCajaPOS.objects.filter(usuario=request.user, estado='abierta').first()
    if not sesion:
        return JsonResponse({'success': False, 'error': 'No tienes una sesión de caja abierta. Por favor, abre una sesión primero.'})

    try:
        import json
        data = json.loads(request.body)
    except Exception:
        return JsonResponse({'success': False, 'error': 'Datos JSON inválidos.'})

    cliente_id = data.get('cliente_id')
    items = data.get('items', [])
    pagos = data.get('pagos', [])
    aplica_iva = data.get('aplica_iva', True)

    # Validar permisos granulares de POS en el backend
    # 1. Desactivar IVA
    if not aplica_iva:
        if not user_has_sales_permission(request, 'punto_de_venta', 'desactivar_iva'):
            return JsonResponse({'success': False, 'error': 'No tienes permisos para desactivar el IVA.'})

    # 2. Descuentos
    from decimal import Decimal
    descuento_val = Decimal(str(data.get('descuento', 0)))
    if descuento_val > 0:
        if not user_has_sales_permission(request, 'punto_de_venta', 'descuento'):
            return JsonResponse({'success': False, 'error': 'No tienes permisos para aplicar descuentos.'})

    # 3. Listas de precios manuales
    from categorias.models import ListaPrecioCosto
    listas_precio_globales = ListaPrecioCosto.objects.filter(empresa=empresa_actual, tipo='precio', activo=True)
    lista_activa_nombre = ""
    for lista in listas_precio_globales:
        if lista.esta_activa_ahora():
            lista_activa_nombre = lista.nombre
            break

    for item in items:
        lista_sel = item.get('lista_seleccionada', '')
        if lista_sel and lista_sel != lista_activa_nombre:
            if not user_has_sales_permission(request, 'punto_de_venta', 'listas'):
                return JsonResponse({'success': False, 'error': f'No tienes permisos para cambiar listas de precios (se detectó selección manual: {lista_sel}).'})

    if not items:
        return JsonResponse({'success': False, 'error': 'El carrito está vacío.'})
    if not pagos:
        return JsonResponse({'success': False, 'error': 'Debes ingresar al menos un método de pago.'})

    from preferencias.models import Sucursal
    sucursal_id = request.session.get('sucursal_id')
    sucursal = None
    if sucursal_id:
        try:
            sucursal = Sucursal.objects.get(id=sucursal_id, empresa=empresa_actual)
        except Sucursal.DoesNotExist:
            pass
    if not sucursal:
        sucursal = Sucursal.objects.filter(empresa=empresa_actual).first()
    if not sucursal:
        return JsonResponse({'success': False, 'error': 'No se detectó sucursal activa.'})

    from clientes.models import Cliente
    cliente = None
    if cliente_id:
        try:
            cliente = Cliente.objects.get(id=cliente_id, empresa=empresa_actual)
        except Cliente.DoesNotExist:
            pass
    if not cliente:
        cliente = sucursal.cliente_defecto
    if not cliente:
        return JsonResponse({'success': False, 'error': 'No hay un cliente configurado por defecto para la sucursal ni seleccionado en el carrito.'})

    from almacenes.models import Almacen, Inventario
    almacen = Almacen.objects.filter(empresa=empresa_actual, sucursal=sucursal).first()
    if not almacen:
        return JsonResponse({'success': False, 'error': 'No se encontró ningún almacén configurado para la sucursal actual para procesar la salida de inventario.'})

    from core.models import Producto, Transaccion
    from pedidos.models import Pedido, DetallePedido
    from ventas.models import OrdenVenta, DetalleOrdenVenta
    from tesoreria.models import PagoPedido, Ingreso, CajaBanco
    from django.db import transaction
    from decimal import Decimal

    try:
        with transaction.atomic():
            # 1. Calcular total_pedido aplicando el factor de descuento proporcional
            descuento = Decimal(str(data.get('descuento', 0)))
            descuento_tipo = data.get('descuento_tipo', 'monto')
            
            subtotal_original = Decimal('0.00')
            for item in items:
                qty = int(item.get('cantidad', 1))
                price = Decimal(str(item.get('precio_unitario', 0)))
                subtotal_original += qty * price

            descuento_monto = Decimal('0.00')
            if descuento > 0:
                if descuento_tipo == 'porcentaje':
                    descuento_monto = subtotal_original * (descuento / 100)
                else:
                    descuento_monto = descuento

            factor = Decimal('1.00')
            if subtotal_original > 0 and descuento_monto > 0:
                factor = (subtotal_original - descuento_monto) / subtotal_original
                if factor < 0:
                    factor = Decimal('0.00')

            total_pedido = Decimal('0.00')
            for item in items:
                prod_id = item.get('producto_id')
                qty = int(item.get('cantidad', 1))
                price = Decimal(str(item.get('precio_unitario', 0))) * factor

                try:
                    producto = Producto.objects.get(id=prod_id, empresa=empresa_actual, estado='activo')
                except Producto.DoesNotExist:
                    raise ValueError(f"El producto con ID {prod_id} no existe o está inactivo.")

                subtotal = qty * price
                porc = (producto.iva or Decimal('0.00')) if aplica_iva else Decimal('0.00')
                iva_monto = subtotal * (porc / 100)
                total_pedido += (subtotal + iva_monto)

            total_pedido = total_pedido.quantize(Decimal('0.01'), rounding='ROUND_HALF_UP')

            # 2. Validar y procesar pagos
            total_pagos_ingresados = Decimal('0.00')
            monto_credito = Decimal('0.00')
            for p in pagos:
                if p.get('forma_pago') == 'credito':
                    monto_credito += Decimal(str(p.get('monto', 0)))
                else:
                    total_pagos_ingresados += Decimal(str(p.get('monto', 0)))

            total_pagos_ingresados = total_pagos_ingresados.quantize(Decimal('0.01'), rounding='ROUND_HALF_UP')
            monto_credito = monto_credito.quantize(Decimal('0.01'), rounding='ROUND_HALF_UP')

            if total_pagos_ingresados + monto_credito < total_pedido:
                raise ValueError(f"El monto total pagado y a crédito (${total_pagos_ingresados + monto_credito:.2f}) es menor al total de la venta (${total_pedido:.2f}).")

            # Si el monto pagado excede el pedido, primero ajustamos la parte a crédito
            cambio = (total_pagos_ingresados + monto_credito) - total_pedido
            if cambio > 0 and monto_credito > 0:
                if monto_credito >= cambio:
                    monto_credito -= cambio
                    cambio = Decimal('0')
                else:
                    cambio -= monto_credito
                    monto_credito = Decimal('0')

            pagos_ajustados = []
            for p in pagos:
                fp = p.get('forma_pago')
                if fp == 'credito':
                    continue
                db_fp = fp
                if fp == 'efectivo':
                    caja_banco = sesion.caja_pos.caja_efectivo
                elif fp in ['tarjeta', 'tarjeta_debito', 'tarjeta_credito']:
                    caja_banco = sesion.caja_pos.banco_tarjeta
                    db_fp = 'tarjeta_debito'
                elif fp == 'transferencia':
                    caja_banco = sesion.caja_pos.banco_transferencia
                else:
                    caja_banco = sesion.caja_pos.caja_efectivo

                if not caja_banco:
                    raise ValueError(f"No se ha configurado la cuenta de destino para el método de pago {fp} en la Caja POS.")

                pagos_ajustados.append({
                    'caja_banco_id': caja_banco.id,
                    'forma_pago': db_fp,
                    'monto': Decimal(str(p.get('monto', 0)))
                })

            if cambio > 0:
                # Restar cambio del pago en efectivo si existe
                efectivo_pago = next((p for p in pagos_ajustados if p['forma_pago'] == 'efectivo'), None)
                if efectivo_pago:
                    if efectivo_pago['monto'] >= cambio:
                        efectivo_pago['monto'] -= cambio
                        cambio = Decimal('0')
                    else:
                        cambio -= efectivo_pago['monto']
                        efectivo_pago['monto'] = Decimal('0')

                # Si aún queda cambio, restar de los demás pagos
                if cambio > 0:
                    for p in pagos_ajustados:
                        if p['monto'] >= cambio:
                            p['monto'] -= cambio
                            cambio = Decimal('0')
                            break
                        else:
                            cambio -= p['monto']
                            p['monto'] = Decimal('0')

            pagos_ajustados = [p for p in pagos_ajustados if p['monto'] > 0]

            # 3. Crear el Pedido y la Orden de Venta (Salida)
            import json
            notas_data = {}
            if descuento > 0:
                notas_data['descuento'] = float(descuento)
                notas_data['descuento_tipo'] = descuento_tipo
                notas_data['descuento_monto'] = float(descuento_monto)

            pedido = Pedido.objects.create(
                cliente=cliente,
                vendedor=request.user,
                empresa=empresa_actual,
                sucursal=sucursal,
                estado='completo',
                aplica_iva=aplica_iva,
                sesion_caja=sesion,
                notas=json.dumps(notas_data) if notas_data else ""
            )

            from django.utils import timezone
            orden_venta = OrdenVenta.objects.create(
                pedido_origen=pedido,
                cliente=cliente,
                vendedor=request.user,
                empresa=empresa_actual,
                sucursal=sucursal,
                estado='surtido',
                estado_entrega='entregado',
                almacen=almacen,
                fecha_surtido=timezone.now()
            )

            # Si hay porción de crédito, registrar el documento de Cuenta por Cobrar
            if monto_credito > 0:
                from clientes.models import Credito
                Credito.objects.create(
                    cliente=cliente,
                    pedido=pedido,
                    monto_total=monto_credito,
                    saldo=monto_credito,
                    empresa=empresa_actual
                )

            # 4. Crear DetallePedido, DetalleOrdenVenta y Transaccion
            for item in items:
                prod_id = item.get('producto_id')
                qty = int(item.get('cantidad', 1))
                price = Decimal(str(item.get('precio_unitario', 0))) * factor
                producto = Producto.objects.get(id=prod_id, empresa=empresa_actual, estado='activo')
                modificadores = item.get('modificadores', [])
                factor_conv = Decimal(str(item.get('factor_conversion', 1.0) or 1.0))
                unidad_medida_sel = item.get('unidad_medida', '')
                qty_base = Decimal(str(qty)) * factor_conv

                if producto.tipo != 'servicio':
                    from core.models import DetalleReceta, ModificadorProducto
                    receta = DetalleReceta.objects.filter(producto_padre=producto)
                    
                    if receta.exists() or modificadores:
                        componentes_req = {}
                        if receta.exists():
                            for r in receta:
                                componentes_req[r.componente.id] = r.cantidad
                        else:
                            componentes_req[producto.id] = Decimal('1.0000')

                        for m_item in modificadores:
                            m_id = m_item.get('id')
                            m_tipo = m_item.get('tipo')
                            if m_tipo == 'sin':
                                if m_id in componentes_req:
                                    componentes_req[m_id] = Decimal('0.0000')
                            elif m_tipo == 'extra':
                                mod_obj = ModificadorProducto.objects.filter(
                                    producto_padre=producto,
                                    producto_modificador_id=m_id,
                                    empresa=empresa_actual
                                ).first()
                                cant_extra = mod_obj.cantidad_modificadora if mod_obj else Decimal('1.0000')
                                componentes_req[m_id] = componentes_req.get(m_id, Decimal('0.0000')) + cant_extra

                        for comp_id, cant_unit in componentes_req.items():
                            if cant_unit > 0:
                                try:
                                    comp_prod = Producto.objects.get(id=comp_id, empresa=empresa_actual, estado='activo')
                                except Producto.DoesNotExist:
                                    raise ValueError(f"El ingrediente/modificador con ID {comp_id} no existe o está inactivo.")
                                
                                if comp_prod.tipo != 'servicio':
                                    cant_req = cant_unit * qty_base
                                    inv_comp = Inventario.objects.filter(almacen=almacen, producto=comp_prod).first()
                                    stock_disp_comp = (inv_comp.cantidad - inv_comp.reservado) if inv_comp else 0
                                    if stock_disp_comp < cant_req:
                                        raise ValueError(f"Stock insuficiente de {comp_prod.nombre} para preparar {producto.nombre}. Disponible: {stock_disp_comp}, Requerido: {cant_req}")
                    else:
                        inv = Inventario.objects.filter(almacen=almacen, producto=producto).first()
                        stock_disp = (inv.cantidad - inv.reservado) if inv else 0
                        if stock_disp < qty_base:
                            unidad_info = f" ({qty} {unidad_medida_sel})" if unidad_medida_sel else ""
                            raise ValueError(f"Stock insuficiente para {producto.nombre}. Disponible: {stock_disp}, Solicitado: {qty_base}{unidad_info}")

                mods_storage_data = {
                    'modificadores': modificadores,
                    'unidad_medida': unidad_medida_sel or (producto.get_unidad_medida_display() or producto.unidad_medida or 'Pz'),
                    'factor_conversion': float(factor_conv)
                }
                mods_storage_json = json.dumps(mods_storage_data)

                detalle = DetallePedido.objects.create(
                    pedido=pedido,
                    producto=producto,
                    cantidad_solicitada=qty,
                    cantidad_entregada=qty,
                    precio_unitario=price,
                    estado_linea='completo',
                    modificadores_json=mods_storage_json
                )

                DetalleOrdenVenta.objects.create(
                    orden_venta=orden_venta,
                    producto=producto,
                    cantidad=qty,
                    precio_unitario=price,
                    modificadores_json=mods_storage_json
                )

                if producto.tipo != 'servicio':
                    from core.models import DetalleReceta
                    receta = DetalleReceta.objects.filter(producto_padre=producto)
                    if receta.exists() or modificadores:
                        if receta.exists():
                            Transaccion.objects.create(
                                producto=producto,
                                almacen=almacen,
                                tipo='produccion',
                                cantidad=qty_base,
                                total=Decimal(qty_base) * producto.precio_costo,
                                empresa=empresa_actual,
                                usuario=request.user,
                                referencia=f"Autoproducción POS Pedido #{pedido.id}",
                                estado='recibida'
                            )
                        for comp_id, cant_unit in componentes_req.items():
                            if cant_unit > 0:
                                try:
                                    comp_prod = Producto.objects.get(id=comp_id, empresa=empresa_actual, estado='activo')
                                except Producto.DoesNotExist:
                                    continue
                                cant_req = cant_unit * qty_base
                                Transaccion.objects.create(
                                    producto=comp_prod,
                                    almacen=almacen,
                                    tipo='produccion',
                                    cantidad=-cant_req,
                                    total=Decimal(cant_req) * comp_prod.precio_costo,
                                    empresa=empresa_actual,
                                    usuario=request.user,
                                    referencia=f"Consumo Receta {producto.nombre} con Modificadores - Pedido #{pedido.id}",
                                    estado='recibida'
                                )

                    if receta.exists() or not modificadores:
                        ref_pres = f" ({qty} {unidad_medida_sel})" if unidad_medida_sel else ""
                        Transaccion.objects.create(
                            producto=producto,
                            almacen=almacen,
                            tipo='venta',
                            cantidad=-qty_base,
                            total=Decimal(qty) * price,
                            empresa=empresa_actual,
                            usuario=request.user,
                            referencia=f"Venta POS Pedido #{pedido.id}{ref_pres}",
                            estado='recibida'
                        )

            # 5. Crear los registros de pago e ingreso
            for idx, p in enumerate(pagos_ajustados):
                caja_id = p['caja_banco_id']
                try:
                    caja_banco = CajaBanco.objects.get(id=caja_id, empresa=empresa_actual, activo=True)
                except CajaBanco.DoesNotExist:
                    raise ValueError(f"La Caja o Banco con ID {caja_id} no es válido o está inactivo.")

                pago_pedido = PagoPedido.objects.create(
                    fecha_pago=timezone.now().date(),
                    forma_pago=p['forma_pago'],
                    referencia=f"Venta POS Pedido #{pedido.id} (Pago {idx+1})",
                    tipo_cambio=Decimal('1.00'),
                    monto=p['monto'],
                    monto_mxn=p['monto'],
                    caja_banco=caja_banco,
                    empresa=empresa_actual,
                    moneda=caja_banco.moneda,
                    pedido=pedido,
                    estado='aplicado'
                )

                Ingreso.objects.create(
                    fecha=timezone.now().date(),
                    concepto=f"Cobro POS - Pedido #{pedido.id} (Pago {idx+1})",
                    monto=p['monto'],
                    moneda=caja_banco.moneda,
                    tipo_cambio=Decimal('1.00'),
                    monto_mxn=p['monto'],
                    forma_pago=p['forma_pago'],
                    caja_banco=caja_banco,
                    referencia=f"Venta POS Pedido #{pedido.id} (Pago {idx+1})",
                    pago_pedido=pago_pedido,
                    estado='aplicado',
                    empresa=empresa_actual,
                    sucursal=sucursal
                )

            # 6. Actualizar acumulados en vivo de la sesión de caja activa
            from django.db.models import Sum
            from clientes.models import Credito
            pagos_sesion = PagoPedido.objects.filter(pedido__sesion_caja=sesion, estado='aplicado')
            sesion.total_ventas_efectivo = pagos_sesion.filter(forma_pago='efectivo').aggregate(Sum('monto_mxn'))['monto_mxn__sum'] or Decimal('0.00')
            sesion.total_ventas_tarjeta = pagos_sesion.filter(forma_pago__in=['tarjeta_debito', 'tarjeta_credito']).aggregate(Sum('monto_mxn'))['monto_mxn__sum'] or Decimal('0.00')
            sesion.total_ventas_transferencia = pagos_sesion.filter(forma_pago='transferencia').aggregate(Sum('monto_mxn'))['monto_mxn__sum'] or Decimal('0.00')
            sesion.total_ventas_credito = Credito.objects.filter(pedido__sesion_caja=sesion).exclude(pedido__estado='cancelado').aggregate(Sum('monto_total'))['monto_total__sum'] or Decimal('0.00')
            sesion.save()

            return JsonResponse({'success': True, 'message': 'Venta registrada y pagada correctamente.', 'pedido_id': pedido.id})

    except ValueError as ve:
        return JsonResponse({'success': False, 'error': str(ve)})
    except Exception as e:
        return JsonResponse({'success': False, 'error': f"Error interno: {str(e)}"})


# ==========================================
# CORTES DE CAJA VIEWS
# ==========================================
from django.contrib.auth.models import User
from tesoreria.models import CajaBanco, PagoPedido
from django.db.models import Sum
from .models import CajaPOS, SesionCajaPOS, CorteZ

@login_required
def cortes_caja_list(request):
    from preferencias.permissions import user_has_sales_permission
    if not user_has_sales_permission(request, 'cortes_de_caja', 'ver'):
        return render(request, 'error_sin_empresa.html', status=403)

    empresa_actual = get_empresa_actual(request)
    if not empresa_actual:
        return render(request, 'error_sin_empresa.html', status=403)

    sucursal_id = request.session.get('sucursal_id')
    from preferencias.models import Sucursal
    sucursal = None
    if sucursal_id:
        try:
            sucursal = Sucursal.objects.get(id=sucursal_id, empresa=empresa_actual)
        except Sucursal.DoesNotExist:
            pass
    if not sucursal:
        sucursal = Sucursal.objects.filter(empresa=empresa_actual).first()

    # Listado de cajas configuradas para esta empresa (todas las sucursales)
    cajas_pos = CajaPOS.objects.filter(empresa=empresa_actual)
    
    # Historial de sesiones (todas las sucursales) y Cortes Z (cierres diarios)
    sesiones_qs = SesionCajaPOS.objects.filter(caja_pos__empresa=empresa_actual).order_by('-fecha_apertura')
    cortes_z_qs = CorteZ.objects.filter(empresa=empresa_actual).order_by('-fecha_creacion')

    # Aplicar filtros
    q = request.GET.get('q', '').strip()
    cajero_id = request.GET.get('cajero', '').strip()
    fecha_str = request.GET.get('fecha', '').strip()
    estado = request.GET.get('estado', '').strip()
    sucursal_filtro_id = request.GET.get('sucursal', '').strip()

    if q:
        from django.db.models import Q
        sesiones_qs = sesiones_qs.filter(
            Q(usuario__username__icontains=q) |
            Q(usuario__first_name__icontains=q) |
            Q(usuario__last_name__icontains=q) |
            Q(caja_pos__nombre__icontains=q) |
            Q(caja_pos__sucursal__nombre__icontains=q)
        )
        cortes_z_qs = cortes_z_qs.filter(
            Q(usuario__username__icontains=q) |
            Q(usuario__first_name__icontains=q) |
            Q(usuario__last_name__icontains=q)
        )

    if cajero_id:
        sesiones_qs = sesiones_qs.filter(usuario_id=cajero_id)
        cortes_z_qs = cortes_z_qs.filter(usuario_id=cajero_id)

    if fecha_str:
        sesiones_qs = sesiones_qs.filter(fecha_apertura__date=fecha_str)
        cortes_z_qs = cortes_z_qs.filter(fecha=fecha_str)

    if estado:
        if estado == 'corte_z':
            sesiones_qs = sesiones_qs.none()
        elif estado in ['abierta', 'cerrada']:
            cortes_z_qs = cortes_z_qs.none()
        else:
            sesiones_qs = sesiones_qs.filter(estado=estado)
            cortes_z_qs = cortes_z_qs.none()

    if sucursal_filtro_id:
        sesiones_qs = sesiones_qs.filter(caja_pos__sucursal_id=sucursal_filtro_id)
        cortes_z_qs = cortes_z_qs.none()

    # Combinar y etiquetar los registros
    from clientes.models import Credito
    from tesoreria.models import Egreso
    sesiones = []
    for s in sesiones_qs:
        pagos_s = PagoPedido.objects.filter(pedido__sesion_caja=s, estado='aplicado').exclude(pedido__estado='cancelado')
        v_ef = pagos_s.filter(forma_pago='efectivo').aggregate(Sum('monto_mxn'))['monto_mxn__sum'] or Decimal('0.00')
        v_tj = pagos_s.filter(forma_pago__in=['tarjeta_debito', 'tarjeta_credito']).aggregate(Sum('monto_mxn'))['monto_mxn__sum'] or Decimal('0.00')
        v_tr = pagos_s.filter(forma_pago='transferencia').aggregate(Sum('monto_mxn'))['monto_mxn__sum'] or Decimal('0.00')
        v_cr = Credito.objects.filter(pedido__sesion_caja=s).exclude(pedido__estado='cancelado').aggregate(Sum('monto_total'))['monto_total__sum'] or Decimal('0.00')
        if (
            s.total_ventas_efectivo != v_ef
            or s.total_ventas_tarjeta != v_tj
            or s.total_ventas_transferencia != v_tr
            or s.total_ventas_credito != v_cr
        ):
            s.total_ventas_efectivo = v_ef
            s.total_ventas_tarjeta = v_tj
            s.total_ventas_transferencia = v_tr
            s.total_ventas_credito = v_cr
            s.save(update_fields=['total_ventas_efectivo', 'total_ventas_tarjeta', 'total_ventas_transferencia', 'total_ventas_credito'])
        s.total_retiros = Egreso.objects.filter(sesion_caja=s, estado='aplicado').aggregate(Sum('monto_mxn'))['monto_mxn__sum'] or Decimal('0.00')
        s.tipo_corte = 'X'
        s.fecha_orden = s.fecha_apertura
        sesiones.append(s)

    for cz in cortes_z_qs:
        cz.total_retiros = Egreso.objects.filter(sesion_caja__corte_z=cz, estado='aplicado').aggregate(Sum('monto_mxn'))['monto_mxn__sum'] or Decimal('0.00')
        cz.tipo_corte = 'Z'
        cz.fecha_orden = cz.fecha_creacion
        sesiones.append(cz)

    # Ordenar por fecha_orden descendente
    sesiones.sort(key=lambda x: x.fecha_orden, reverse=True)

    # Datos para filtros y modales de creación
    sucursales = Sucursal.objects.filter(empresa=empresa_actual).order_by('nombre')
    usuarios = User.objects.filter(is_active=True, username__contains=f"@{empresa_actual.subdominio}").order_by('username')
    cajas_efectivo = CajaBanco.objects.filter(empresa=empresa_actual, activo=True, tipo='caja')
    if not cajas_efectivo.exists():
        cajas_efectivo = CajaBanco.objects.filter(empresa=empresa_actual, activo=True)
        
    bancos = CajaBanco.objects.filter(empresa=empresa_actual, activo=True, tipo='banco')
    if not bancos.exists():
        bancos = CajaBanco.objects.filter(empresa=empresa_actual, activo=True)

    filtros = {
        'q': q,
        'cajero': cajero_id,
        'fecha': fecha_str,
        'estado': estado,
        'sucursal': sucursal_filtro_id,
    }

    contexto = {
        'cajas_pos': cajas_pos,
        'sesiones': sesiones,
        'usuarios': usuarios,
        'sucursales': sucursales,
        'cajas_efectivo': cajas_efectivo,
        'bancos': bancos,
        'empresa': empresa_actual,
        'sucursal': sucursal,
        'filtros': filtros,
        'section': 'cortes_caja',
    }
    return render(request, 'ventas/cortes_caja.html', contexto)


@login_required
@require_POST
def crear_caja_pos_ajax(request):
    from preferencias.permissions import user_has_sales_permission
    caja_id = request.POST.get('caja_id')
    
    if not user_has_sales_permission(request, 'cortes_de_caja', 'nueva_caja'):
        return JsonResponse({'success': False, 'error': 'No tienes permisos para configurar cajas.'})

    empresa_actual = get_empresa_actual(request)
    if not empresa_actual:
        return JsonResponse({'success': False, 'error': 'Empresa no encontrada.'})

    sucursal_id = request.session.get('sucursal_id')
    from preferencias.models import Sucursal
    sucursal = None
    if sucursal_id:
        try:
            sucursal = Sucursal.objects.get(id=sucursal_id, empresa=empresa_actual)
        except Sucursal.DoesNotExist:
            pass
    if not sucursal:
        sucursal = Sucursal.objects.filter(empresa=empresa_actual).first()

    nombre = request.POST.get('nombre')
    usuario_id = request.POST.get('usuario_asignado')
    caja_efectivo_id = request.POST.get('caja_efectivo')
    banco_tarjeta_id = request.POST.get('banco_tarjeta')
    banco_transferencia_id = request.POST.get('banco_transferencia')

    if not (nombre and usuario_id and caja_efectivo_id and banco_tarjeta_id and banco_transferencia_id):
        return JsonResponse({'success': False, 'error': 'Todos los campos son obligatorios.'})

    try:
        usuario = User.objects.get(id=usuario_id, is_active=True)
        caja_efectivo = CajaBanco.objects.get(id=caja_efectivo_id, empresa=empresa_actual)
        banco_tarjeta = CajaBanco.objects.get(id=banco_tarjeta_id, empresa=empresa_actual)
        banco_transferencia = CajaBanco.objects.get(id=banco_transferencia_id, empresa=empresa_actual)

        if caja_id:
            try:
                caja = CajaPOS.objects.get(id=caja_id, empresa=empresa_actual)
                caja.nombre = nombre
                caja.usuario_asignado = usuario
                caja.caja_efectivo = caja_efectivo
                caja.banco_tarjeta = banco_tarjeta
                caja.banco_transferencia = banco_transferencia
                caja.save()
                return JsonResponse({'success': True, 'message': 'Caja de punto de venta actualizada correctamente.'})
            except CajaPOS.DoesNotExist:
                return JsonResponse({'success': False, 'error': 'La caja a editar no existe.'})
        else:
            caja = CajaPOS.objects.create(
                nombre=nombre,
                usuario_asignado=usuario,
                caja_efectivo=caja_efectivo,
                banco_tarjeta=banco_tarjeta,
                banco_transferencia=banco_transferencia,
                estado='cerrada',
                empresa=empresa_actual,
                sucursal=sucursal
            )
            return JsonResponse({'success': True, 'message': 'Caja de punto de venta creada correctamente.'})
    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)})


@login_required
@require_POST
def cambiar_estado_caja_pos_ajax(request, caja_id):
    from preferencias.permissions import user_has_sales_permission
    if not user_has_sales_permission(request, 'cortes_de_caja', 'cajas'):
        return JsonResponse({'success': False, 'error': 'No tienes permisos para modificar cajas.'})

    empresa_actual = get_empresa_actual(request)
    caja = get_object_or_404(CajaPOS, id=caja_id, empresa=empresa_actual)

    nuevo_estado = request.POST.get('estado')
    if nuevo_estado not in ['abierta', 'cerrada']:
        return JsonResponse({'success': False, 'error': 'Estado inválido.'})

    caja.estado = nuevo_estado
    caja.save()
    return JsonResponse({'success': True, 'message': f'La caja ahora está {caja.get_estado_display().lower()}.'})


@login_required
@require_POST
def eliminar_caja_pos_ajax(request, caja_id):
    from django.db.models import ProtectedError
    from preferencias.permissions import user_has_sales_permission
    if not (
        user_has_sales_permission(request, 'cortes_de_caja', 'cajas')
        or user_has_sales_permission(request, 'cortes_de_caja', 'nueva_caja')
    ):
        return JsonResponse({'success': False, 'error': 'No tienes permisos para eliminar cajas.'})

    empresa_actual = get_empresa_actual(request)
    if not empresa_actual:
        return JsonResponse({'success': False, 'error': 'Empresa no encontrada.'})

    caja = CajaPOS.objects.filter(id=caja_id, empresa=empresa_actual).first()
    if not caja:
        return JsonResponse({'success': False, 'error': 'Caja no encontrada.'})

    if caja.sesiones.filter(estado='abierta').exists():
        return JsonResponse({'success': False, 'error': 'No puedes eliminar una caja que tiene una sesión abierta.'})

    try:
        nombre_caja = caja.nombre
        caja.delete()
        return JsonResponse({'success': True, 'message': f'Caja "{nombre_caja}" eliminada correctamente.'})
    except ProtectedError:
        return JsonResponse({'success': False, 'error': 'No se puede eliminar la caja porque tiene registros vinculados.'})
    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)})


@login_required
@require_POST
def eliminar_corte_caja_ajax(request, registro_id):
    from django.db.models import ProtectedError
    from preferencias.permissions import user_has_sales_permission
    if not (
        user_has_sales_permission(request, 'cortes_de_caja', 'hacer_corte')
        or user_has_sales_permission(request, 'cortes_de_caja', 'ver')
    ):
        return JsonResponse({'success': False, 'error': 'No tienes permisos para eliminar cortes de caja.'})

    empresa_actual = get_empresa_actual(request)
    if not empresa_actual:
        return JsonResponse({'success': False, 'error': 'Empresa no encontrada.'})

    tipo = (request.POST.get('tipo') or 'X').strip().upper()

    try:
        if tipo == 'Z':
            corte_z = CorteZ.objects.filter(id=registro_id, empresa=empresa_actual).first()
            if not corte_z:
                return JsonResponse({'success': False, 'error': 'Corte Z no encontrado.'})
            corte_z.delete()
            return JsonResponse({'success': True, 'message': 'Corte Z eliminado correctamente.'})
        else:
            sesion = SesionCajaPOS.objects.filter(id=registro_id, caja_pos__empresa=empresa_actual).first()
            if not sesion:
                return JsonResponse({'success': False, 'error': 'Corte de caja no encontrado.'})
            if sesion.estado == 'abierta':
                return JsonResponse({'success': False, 'error': 'No puedes eliminar una sesión abierta. Realiza el corte primero.'})
            sesion.delete()
            return JsonResponse({'success': True, 'message': 'Corte de caja eliminado correctamente.'})
    except ProtectedError:
        return JsonResponse({'success': False, 'error': 'No se puede eliminar el corte porque tiene ventas o movimientos vinculados.'})
    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)})


@login_required
@require_POST
def apertura_sesion_pos_ajax(request):
    empresa_actual = get_empresa_actual(request)
    if not empresa_actual:
        return JsonResponse({'success': False, 'error': 'Empresa no encontrada.'})

    caja_id = request.POST.get('caja_id')
    monto_inicial_str = request.POST.get('monto_inicial', '0.00')

    try:
        monto_inicial = Decimal(monto_inicial_str)
    except Exception:
        return JsonResponse({'success': False, 'error': 'Monto inicial inválido.'})

    if not caja_id:
        return JsonResponse({'success': False, 'error': 'Debes seleccionar una caja registradora.'})

    # Verificar si el usuario ya tiene una sesión abierta
    sesion_abierta = SesionCajaPOS.objects.filter(usuario=request.user, estado='abierta').first()
    if sesion_abierta:
        request.session['sesion_caja_id'] = sesion_abierta.id
        return JsonResponse({'success': True, 'message': 'Ya tenías una sesión activa.', 'sesion_id': sesion_abierta.id})

    try:
        caja_pos = CajaPOS.objects.get(id=caja_id, empresa=empresa_actual, estado='abierta')
        # Crear la sesión
        sesion = SesionCajaPOS.objects.create(
            caja_pos=caja_pos,
            usuario=request.user,
            monto_inicial=monto_inicial,
            estado='abierta'
        )
        request.session['sesion_caja_id'] = sesion.id
        return JsonResponse({'success': True, 'message': 'Sesión de caja abierta correctamente.', 'sesion_id': sesion.id})
    except CajaPOS.DoesNotExist:
        return JsonResponse({'success': False, 'error': 'La caja seleccionada no está habilitada o abierta por administración.'})
    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)})


@login_required
def obtener_totales_sesion_ajax(request):
    from preferencias.permissions import user_has_sales_permission
    if not (user_has_sales_permission(request, 'punto_de_venta', 'hacer_corte_pos') or user_has_sales_permission(request, 'punto_de_venta', 'ver')):
        return JsonResponse({'success': False, 'error': 'No tienes permisos para consultar la sesión de caja.'}, status=403)

    empresa_actual = get_empresa_actual(request)
    sesion_id = request.session.get('sesion_caja_id')
    sesion = None
    if sesion_id:
        sesion = SesionCajaPOS.objects.filter(id=sesion_id, usuario=request.user, estado='abierta').first()
    if not sesion:
        sesion = SesionCajaPOS.objects.filter(usuario=request.user, estado='abierta').first()

    if not sesion:
        return JsonResponse({'success': False, 'error': 'No hay sesión de caja abierta.'})

    # Calcular montos dinámicamente de los pagos aplicados
    pagos = PagoPedido.objects.filter(pedido__sesion_caja=sesion, estado='aplicado')
    
    ventas_efectivo = pagos.filter(forma_pago='efectivo').aggregate(Sum('monto_mxn'))['monto_mxn__sum'] or Decimal('0.00')
    ventas_tarjeta = pagos.filter(forma_pago__in=['tarjeta_debito', 'tarjeta_credito']).aggregate(Sum('monto_mxn'))['monto_mxn__sum'] or Decimal('0.00')
    ventas_transferencia = pagos.filter(forma_pago='transferencia').aggregate(Sum('monto_mxn'))['monto_mxn__sum'] or Decimal('0.00')
    
    from clientes.models import Credito
    from tesoreria.models import Egreso
    ventas_credito = Credito.objects.filter(pedido__sesion_caja=sesion).exclude(pedido__estado='cancelado').aggregate(Sum('monto_total'))['monto_total__sum'] or Decimal('0.00')
    total_retiros = Egreso.objects.filter(sesion_caja=sesion, estado='aplicado').aggregate(Sum('monto_mxn'))['monto_mxn__sum'] or Decimal('0.00')

    efectivo_estimado = sesion.monto_inicial + ventas_efectivo - total_retiros

    return JsonResponse({
        'success': True,
        'caja_nombre': sesion.caja_pos.nombre,
        'monto_inicial': float(sesion.monto_inicial),
        'ventas_efectivo': float(ventas_efectivo),
        'ventas_tarjeta': float(ventas_tarjeta),
        'ventas_transferencia': float(ventas_transferencia),
        'ventas_credito': float(ventas_credito),
        'total_retiros': float(total_retiros),
        'efectivo_estimado': float(efectivo_estimado),
        'fecha_apertura': sesion.fecha_apertura.strftime('%Y-%m-%d %H:%M:%S')
    })


@login_required
@require_POST
def cierre_sesion_pos_ajax(request):
    from preferencias.permissions import user_has_sales_permission
    if not user_has_sales_permission(request, 'punto_de_venta', 'hacer_corte_pos'):
        return JsonResponse({'success': False, 'error': 'No tienes permisos para realizar el corte de caja.'}, status=403)

    empresa_actual = get_empresa_actual(request)
    sesion_id = request.session.get('sesion_caja_id')
    sesion = None
    if sesion_id:
        sesion = SesionCajaPOS.objects.filter(id=sesion_id, usuario=request.user, estado='abierta').first()
    if not sesion:
        sesion = SesionCajaPOS.objects.filter(usuario=request.user, estado='abierta').first()

    if not sesion:
        return JsonResponse({'success': False, 'error': 'No hay sesión de caja activa para cerrar.'})

    monto_final_str = request.POST.get('monto_final_efectivo', '0.00')
    try:
        monto_final = Decimal(monto_final_str)
    except Exception:
        return JsonResponse({'success': False, 'error': 'Monto final de efectivo inválido.'})
    
    try:
        # Calcular los montos dinámicos del sistema para congelarlos (excluyendo ventas canceladas)
        pagos = PagoPedido.objects.filter(pedido__sesion_caja=sesion, estado='aplicado').exclude(pedido__estado='cancelado')
        
        ventas_efectivo = pagos.filter(forma_pago='efectivo').aggregate(Sum('monto_mxn'))['monto_mxn__sum'] or Decimal('0.00')
        ventas_tarjeta = pagos.filter(forma_pago__in=['tarjeta_debito', 'tarjeta_credito']).aggregate(Sum('monto_mxn'))['monto_mxn__sum'] or Decimal('0.00')
        ventas_transferencia = pagos.filter(forma_pago='transferencia').aggregate(Sum('monto_mxn'))['monto_mxn__sum'] or Decimal('0.00')
        
        from clientes.models import Credito
        ventas_credito = Credito.objects.filter(pedido__sesion_caja=sesion).exclude(pedido__estado='cancelado').aggregate(Sum('monto_total'))['monto_total__sum'] or Decimal('0.00')

        with transaction.atomic():
            # Actualizar la sesión
            sesion.monto_final_efectivo = monto_final
            sesion.total_ventas_efectivo = ventas_efectivo
            sesion.total_ventas_tarjeta = ventas_tarjeta
            sesion.total_ventas_transferencia = ventas_transferencia
            sesion.total_ventas_credito = ventas_credito
            sesion.estado = 'cerrada'
            sesion.fecha_cierre = timezone.now()
            sesion.save()

            # Cerrar también la caja POS asociada (para exigir apertura del administrador la siguiente vez)
            caja = sesion.caja_pos
            caja.estado = 'cerrada'
            caja.save()

            # Limpiar la variable de sesión
            if 'sesion_caja_id' in request.session:
                del request.session['sesion_caja_id']

        return JsonResponse({
            'success': True, 
            'message': 'Corte y cierre de caja procesado correctamente.',
            'sesion_id': sesion.id
        })
    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)})

@login_required
@require_POST
def cierre_sesion_pos_por_id_ajax(request, sesion_id):
    from preferencias.permissions import user_has_sales_permission
    if not user_has_sales_permission(request, 'cortes_de_caja', 'hacer_corte'):
        return JsonResponse({'success': False, 'error': 'No tienes permisos para realizar el corte de caja.'}, status=403)

    empresa_actual = get_empresa_actual(request)
    if not empresa_actual:
        return JsonResponse({'success': False, 'error': 'Empresa no encontrada.'})

    from django.shortcuts import get_object_or_404
    from django.utils import timezone
    from decimal import Decimal
    from django.db import transaction
    from django.db.models import Sum
    from tesoreria.models import PagoPedido
    
    sesion = get_object_or_404(SesionCajaPOS, id=sesion_id, caja_pos__empresa=empresa_actual, estado='abierta')

    monto_final_str = request.POST.get('monto_final_efectivo', '0.00')
    try:
        monto_final = Decimal(monto_final_str)
    except Exception:
        return JsonResponse({'success': False, 'error': 'Monto final de efectivo inválido.'})
    try:
        # Calcular los montos dinámicos del sistema para congelarlos (excluyendo ventas canceladas)
        pagos = PagoPedido.objects.filter(pedido__sesion_caja=sesion, estado='aplicado').exclude(pedido__estado='cancelado')
        
        ventas_efectivo = pagos.filter(forma_pago='efectivo').aggregate(Sum('monto_mxn'))['monto_mxn__sum'] or Decimal('0.00')
        ventas_tarjeta = pagos.filter(forma_pago__in=['tarjeta_debito', 'tarjeta_credito']).aggregate(Sum('monto_mxn'))['monto_mxn__sum'] or Decimal('0.00')
        ventas_transferencia = pagos.filter(forma_pago='transferencia').aggregate(Sum('monto_mxn'))['monto_mxn__sum'] or Decimal('0.00')
        
        from clientes.models import Credito
        ventas_credito = Credito.objects.filter(pedido__sesion_caja=sesion).exclude(pedido__estado='cancelado').aggregate(Sum('monto_total'))['monto_total__sum'] or Decimal('0.00')

        with transaction.atomic():
            # Actualizar la sesión
            sesion.monto_final_efectivo = monto_final
            sesion.total_ventas_efectivo = ventas_efectivo
            sesion.total_ventas_tarjeta = ventas_tarjeta
            sesion.total_ventas_transferencia = ventas_transferencia
            sesion.total_ventas_credito = ventas_credito
            sesion.estado = 'cerrada'
            sesion.fecha_cierre = timezone.now()
            sesion.save()

            # Cerrar también la caja POS asociada
            caja = sesion.caja_pos
            caja.estado = 'cerrada'
            caja.save()

        return JsonResponse({
            'success': True, 
            'message': 'Corte y cierre de caja procesado correctamente.',
            'sesion_id': sesion.id
        })
    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)})


@login_required
def obtener_ventas_sesion_ajax(request, sesion_id):
    from preferencias.permissions import user_has_sales_permission
    if not (user_has_sales_permission(request, 'cortes_de_caja', 'ver_ventas') or user_has_sales_permission(request, 'punto_de_venta', 'ver')):
        return JsonResponse({'success': False, 'error': 'No tienes permisos para ver ventas de la sesión.'}, status=403)

    from pedidos.models import Pedido
    from tesoreria.models import PagoPedido
    
    empresa_actual = get_empresa_actual(request)
    if not empresa_actual:
        return JsonResponse({'success': False, 'error': 'No se encontró empresa activa.'}, status=403)
        
    try:
        sesion = SesionCajaPOS.objects.get(id=sesion_id, caja_pos__empresa=empresa_actual)
        pedidos = Pedido.objects.filter(sesion_caja=sesion).order_by('-fecha_creacion')
        
        from decimal import Decimal
        total_subtotal = Decimal('0.00')
        total_iva = Decimal('0.00')
        total_final = Decimal('0.00')

        devoluciones_subtotal = Decimal('0.00')
        devoluciones_iva = Decimal('0.00')
        devoluciones_total = Decimal('0.00')

        brutas_subtotal = Decimal('0.00')
        brutas_iva = Decimal('0.00')
        brutas_total = Decimal('0.00')
        
        ventas_data = []
        for p in pedidos:
            # Obtener desglose de pagos
            pagos = PagoPedido.objects.filter(pedido=p)
            desglose_pagos = ", ".join([f"{pag.get_forma_pago_display()}: ${pag.monto:,.2f}" for pag in pagos])
            if not desglose_pagos:
                desglose_pagos = "Sin pagos registrados"
                
            p_subtotal = Decimal('0.00')
            p_iva = Decimal('0.00')
            for d in p.detalles.all():
                p_subtotal += d.subtotal
                p_iva += d.iva_monto

            brutas_subtotal += p_subtotal
            brutas_iva += p_iva
            brutas_total += p.total_pedido
                
            if p.estado == 'cancelado':
                devoluciones_subtotal += p_subtotal
                devoluciones_iva += p_iva
                devoluciones_total += p.total_pedido
            else:
                total_subtotal += p_subtotal
                total_iva += p_iva
                total_final += p.total_pedido
                
            ventas_data.append({
                'id': p.id,
                'fecha': p.fecha_creacion.strftime('%d/%m/%Y %H:%M'),
                'cliente': str(p.cliente),
                'subtotal': float(p_subtotal),
                'iva': float(p_iva),
                'total': float(p.total_pedido),
                'estado': p.get_estado_display(),
                'estado_raw': p.estado,
                'pagos': desglose_pagos
            })
            
        return JsonResponse({
            'success': True, 
            'ventas': ventas_data,
            'subtotal': float(total_subtotal),
            'iva': float(total_iva),
            'total': float(total_final),
            'devoluciones_subtotal': float(devoluciones_subtotal),
            'devoluciones_iva': float(devoluciones_iva),
            'devoluciones_total': float(devoluciones_total),
            'brutas_subtotal': float(brutas_subtotal),
            'brutas_iva': float(brutas_iva),
            'brutas_total': float(brutas_total)
        })
    except SesionCajaPOS.DoesNotExist:
        return JsonResponse({'success': False, 'error': 'La sesión de caja no existe o no pertenece a la empresa.'}, status=404)
    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)})

@login_required
def obtener_articulos_sesion_ajax(request, sesion_id):
    from preferencias.permissions import user_has_sales_permission
    if not user_has_sales_permission(request, 'cortes_de_caja', 'ver_articulos'):
        return JsonResponse({'success': False, 'error': 'No tienes permisos para ver artículos de la sesión.'}, status=403)

    from pedidos.models import DetallePedido
    
    empresa_actual = get_empresa_actual(request)
    if not empresa_actual:
        return JsonResponse({'success': False, 'error': 'No se encontró empresa activa.'}, status=403)
        
    try:
        sesion = SesionCajaPOS.objects.get(id=sesion_id, caja_pos__empresa=empresa_actual)
        detalles = DetallePedido.objects.filter(pedido__sesion_caja=sesion).select_related('producto')
        
        from collections import defaultdict
        from decimal import Decimal
        items_map = defaultdict(lambda: {
            'nombre': '',
            'cantidad': 0,
            'subtotal': Decimal('0.00'),
            'iva': Decimal('0.00'),
            'total': Decimal('0.00')
        })
        
        session_subtotal = Decimal('0.00')
        session_iva = Decimal('0.00')
        session_total = Decimal('0.00')
        
        for d in detalles:
            prod_id = d.producto.id
            items_map[prod_id]['nombre'] = d.producto.nombre
            items_map[prod_id]['cantidad'] += d.cantidad_solicitada
            items_map[prod_id]['subtotal'] += d.subtotal
            items_map[prod_id]['iva'] += d.iva_monto
            items_map[prod_id]['total'] += d.total
            
            session_subtotal += d.subtotal
            session_iva += d.iva_monto
            session_total += d.total
            
        articulos_data = []
        for prod_id, info in items_map.items():
            articulos_data.append({
                'id': prod_id,
                'nombre': info['nombre'],
                'cantidad': info['cantidad'],
                'subtotal': float(info['subtotal']),
                'iva': float(info['iva']),
                'total': float(info['total'])
            })
            
        articulos_data.sort(key=lambda x: x['cantidad'], reverse=True)
            
        return JsonResponse({
            'success': True, 
            'articulos': articulos_data,
            'subtotal': float(session_subtotal),
            'iva': float(session_iva),
            'total': float(session_total)
        })
    except SesionCajaPOS.DoesNotExist:
        return JsonResponse({'success': False, 'error': 'La sesión de caja no existe o no pertenece a la empresa.'}, status=404)
    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)})

@login_required
def imprimir_corte_ticket(request, sesion_id):
    from preferencias.permissions import user_has_sales_permission
    if not user_has_sales_permission(request, 'cortes_de_caja', 'imprimir_articulo'):
        from django.http import HttpResponseForbidden
        return HttpResponseForbidden("No tienes permisos para imprimir este corte.")

    from django.db.models import Sum
    from tesoreria.models import PagoPedido
    from decimal import Decimal
    from django.http import Http404
    
    empresa_actual = get_empresa_actual(request)
    if not empresa_actual:
        from django.http import HttpResponseForbidden
        return HttpResponseForbidden("Empresa no configurada.")
        
    try:
        sesion = SesionCajaPOS.objects.get(id=sesion_id, caja_pos__empresa=empresa_actual)
    except SesionCajaPOS.DoesNotExist:
        raise Http404("La sesión de caja no existe o no pertenece a la empresa.")
        
    # Calcular montos dinámicamente de los pagos aplicados
    pagos = PagoPedido.objects.filter(pedido__sesion_caja=sesion, estado='aplicado')
    
    ventas_efectivo = pagos.filter(forma_pago='efectivo').aggregate(Sum('monto_mxn'))['monto_mxn__sum'] or Decimal('0.00')
    ventas_tarjeta = pagos.filter(forma_pago__in=['tarjeta_debito', 'tarjeta_credito']).aggregate(Sum('monto_mxn'))['monto_mxn__sum'] or Decimal('0.00')
    ventas_transferencia = pagos.filter(forma_pago='transferencia').aggregate(Sum('monto_mxn'))['monto_mxn__sum'] or Decimal('0.00')
    
    from clientes.models import Credito
    from tesoreria.models import Egreso
    ventas_credito = Credito.objects.filter(pedido__sesion_caja=sesion).exclude(pedido__estado='cancelado').aggregate(Sum('monto_total'))['monto_total__sum'] or Decimal('0.00')
    
    retiros_qs = Egreso.objects.filter(sesion_caja=sesion, estado='aplicado').select_related('proveedor').order_by('fecha_registro', 'id')
    total_retiros = retiros_qs.aggregate(Sum('monto_mxn'))['monto_mxn__sum'] or Decimal('0.00')

    total_ventas = ventas_efectivo + ventas_tarjeta + ventas_transferencia + ventas_credito
    efectivo_estimado = sesion.monto_inicial + ventas_efectivo - total_retiros
    
    # Calcular subtotal e IVA de los productos vendidos
    from pedidos.models import DetallePedido, Pedido
    detalles = DetallePedido.objects.filter(pedido__sesion_caja=sesion).exclude(pedido__estado='cancelado')
    
    session_subtotal = Decimal('0.00')
    session_iva = Decimal('0.00')
    session_total = Decimal('0.00')
    for d in detalles:
        session_subtotal += d.subtotal
        session_iva += d.iva_monto
        session_total += d.total

    pedidos_sesion = Pedido.objects.filter(sesion_caja=sesion).exclude(estado='cancelado')

    # Calcular descuentos aplicados en la sesión
    total_descuentos = Decimal('0.00')
    for ped in pedidos_sesion:
        if ped.notas:
            try:
                import json
                notas_data = json.loads(ped.notas)
                if isinstance(notas_data, dict):
                    total_descuentos += Decimal(str(notas_data.get('descuento_monto', 0.00)))
            except Exception:
                pass
    original_subtotal = session_subtotal + total_descuentos

    # Calcular desglose de subtotales, IVAs y totales por forma de pago
    subtotal_efectivo = Decimal('0.00')
    iva_efectivo = Decimal('0.00')
    total_efectivo = Decimal('0.00')
    
    subtotal_tarjeta = Decimal('0.00')
    iva_tarjeta = Decimal('0.00')
    total_tarjeta = Decimal('0.00')
    
    subtotal_transferencia = Decimal('0.00')
    iva_transferencia = Decimal('0.00')
    total_transferencia = Decimal('0.00')
    
    subtotal_credito = Decimal('0.00')
    iva_credito = Decimal('0.00')
    total_credito = Decimal('0.00')
    
    for ped in pedidos_sesion:
        ped_subtotal = Decimal('0.00')
        ped_iva = Decimal('0.00')
        ped_total = Decimal('0.00')
        for d in ped.detalles.all():
            ped_subtotal += d.subtotal
            ped_iva += d.iva_monto
            ped_total += d.total
            
        pagos_pedido = PagoPedido.objects.filter(pedido=ped, estado='aplicado')
        ped_pagado_efectivo = sum(p.monto_mxn for p in pagos_pedido.filter(forma_pago='efectivo')) or Decimal('0.00')
        ped_pagado_tarjeta = sum(p.monto_mxn for p in pagos_pedido.filter(forma_pago__in=['tarjeta_debito', 'tarjeta_credito'])) or Decimal('0.00')
        ped_pagado_transferencia = sum(p.monto_mxn for p in pagos_pedido.filter(forma_pago='transferencia')) or Decimal('0.00')
        
        ped_pagado_credito = Credito.objects.filter(pedido=ped).aggregate(Sum('monto_total'))['monto_total__sum'] or Decimal('0.00')
        
        ped_mapped_total = ped_pagado_efectivo + ped_pagado_tarjeta + ped_pagado_transferencia + ped_pagado_credito
        
        if ped_mapped_total > 0:
            if ped_pagado_efectivo > 0:
                prop = ped_pagado_efectivo / ped_mapped_total
                subtotal_efectivo += ped_subtotal * prop
                iva_efectivo += ped_iva * prop
                total_efectivo += ped_total * prop
            if ped_pagado_tarjeta > 0:
                prop = ped_pagado_tarjeta / ped_mapped_total
                subtotal_tarjeta += ped_subtotal * prop
                iva_tarjeta += ped_iva * prop
                total_tarjeta += ped_total * prop
            if ped_pagado_transferencia > 0:
                prop = ped_pagado_transferencia / ped_mapped_total
                subtotal_transferencia += ped_subtotal * prop
                iva_transferencia += ped_iva * prop
                total_transferencia += ped_total * prop
            if ped_pagado_credito > 0:
                prop = ped_pagado_credito / ped_mapped_total
                subtotal_credito += ped_subtotal * prop
                iva_credito += ped_iva * prop
                total_credito += ped_total * prop
    
    if sesion.estado == 'cerrada':
        monto_final = sesion.monto_final_efectivo
        diferencia = monto_final - efectivo_estimado
    else:
        monto_final = None
        diferencia = None

    # Agrupar productos vendidos si se solicita en la URL
    incluir_articulos = request.GET.get('incluir_articulos') == 'true'
    articulos_data = []
    if incluir_articulos:
        from collections import defaultdict
        items_map = defaultdict(lambda: {
            'nombre': '',
            'cantidad': 0,
            'total': Decimal('0.00')
        })
        for d in detalles:
            prod_id = d.producto.id
            items_map[prod_id]['nombre'] = d.producto.nombre
            items_map[prod_id]['cantidad'] += d.cantidad_solicitada
            items_map[prod_id]['total'] += d.total
            
        for prod_id, info in items_map.items():
            articulos_data.append({
                'nombre': info['nombre'],
                'cantidad': info['cantidad'],
                'total': info['total']
            })
        # Ordenar de mayor a menor cantidad
        articulos_data.sort(key=lambda x: x['cantidad'], reverse=True)
        
    context = {
        'sesion': sesion,
        'ventas_efectivo': ventas_efectivo,
        'ventas_tarjeta': ventas_tarjeta,
        'ventas_transferencia': ventas_transferencia,
        'ventas_credito': ventas_credito,
        'total_ventas': total_ventas,
        'retiros': retiros_qs,
        'total_retiros': total_retiros,
        'efectivo_estimado': efectivo_estimado,
        'monto_final': monto_final,
        'diferencia': diferencia,
        'empresa': empresa_actual,
        'session_subtotal': session_subtotal,
        'session_iva': session_iva,
        'session_total': session_total,
        'total_descuentos': total_descuentos,
        'original_subtotal': original_subtotal,
        'subtotal_efectivo': subtotal_efectivo,
        'iva_efectivo': iva_efectivo,
        'total_efectivo': total_efectivo,
        'subtotal_tarjeta': subtotal_tarjeta,
        'iva_tarjeta': iva_tarjeta,
        'total_tarjeta': total_tarjeta,
        'subtotal_transferencia': subtotal_transferencia,
        'iva_transferencia': iva_transferencia,
        'total_transferencia': total_transferencia,
        'subtotal_credito': subtotal_credito,
        'iva_credito': iva_credito,
        'total_credito': total_credito,
        'incluir_articulos': incluir_articulos,
        'articulos': articulos_data
    }
    
    return render(request, 'ventas/ticket_corte.html', context)


# ==============================================================================
# VISTAS PARA EL CORTE Z (CIERRE DIARIO DE CAJAS)
# ==============================================================================

@login_required
@require_POST
def generar_corte_z_ajax(request):
    from preferencias.permissions import user_has_sales_permission
    if not user_has_sales_permission(request, 'cortes_de_caja', 'hacer_corte'):
        return JsonResponse({'success': False, 'error': 'No tienes permisos para generar un Corte Z.'})

    empresa_actual = get_empresa_actual(request)
    if not empresa_actual:
        return JsonResponse({'success': False, 'error': 'Empresa no configurada.'})

    fecha_str = request.POST.get('fecha')
    if not fecha_str:
        return JsonResponse({'success': False, 'error': 'La fecha es requerida.'})

    try:
        from datetime import datetime
        fecha = datetime.strptime(fecha_str, '%Y-%m-%d').date()
    except ValueError:
        return JsonResponse({'success': False, 'error': 'Formato de fecha inválido.'})

    # Verificar si ya existe un Corte Z para esta fecha y empresa
    from django.db import IntegrityError, transaction
    
    if CorteZ.objects.filter(empresa=empresa_actual, fecha=fecha).exists():
        return JsonResponse({'success': False, 'error': f'Ya se ha generado un Corte Z para la fecha {fecha.strftime("%d/%m/%Y")}.'})

    # Filtrar sesiones cerradas en esa fecha de cierre que no tengan Corte Z asignado
    sesiones_pendientes = SesionCajaPOS.objects.filter(
        caja_pos__empresa=empresa_actual,
        estado='cerrada',
        fecha_cierre__date=fecha,
        corte_z__isnull=True
    )

    if not sesiones_pendientes.exists():
        return JsonResponse({'success': False, 'error': f'No hay turnos cerrados pendientes de Corte Z para la fecha {fecha.strftime("%d/%m/%Y")}.'})

    # Consolidar totales
    from decimal import Decimal
    monto_inicial = Decimal('0.00')
    monto_final_efectivo = Decimal('0.00')
    total_efectivo = Decimal('0.00')
    total_tarjeta = Decimal('0.00')
    total_transferencia = Decimal('0.00')
    total_credito = Decimal('0.00')
    total_ventas = Decimal('0.00')

    for s in sesiones_pendientes:
        monto_inicial += s.monto_inicial
        monto_final_efectivo += s.monto_final_efectivo or Decimal('0.00')
        total_efectivo += s.total_ventas_efectivo
        total_tarjeta += s.total_ventas_tarjeta
        total_transferencia += s.total_ventas_transferencia
        total_credito += s.total_ventas_credito
        total_ventas += s.total_ventas

    try:
        with transaction.atomic():
            corte_z = CorteZ.objects.create(
                empresa=empresa_actual,
                fecha=fecha,
                usuario=request.user,
                monto_inicial=monto_inicial,
                monto_final_efectivo=monto_final_efectivo,
                total_efectivo=total_efectivo,
                total_tarjeta=total_tarjeta,
                total_transferencia=total_transferencia,
                total_credito=total_credito,
                total_ventas=total_ventas
            )
            # Vincular las sesiones al nuevo Corte Z
            sesiones_pendientes.update(corte_z=corte_z)
            
        return JsonResponse({'success': True, 'corte_z_id': corte_z.id})
    except IntegrityError:
        return JsonResponse({'success': False, 'error': 'Error de integridad al guardar el Corte Z. Posiblemente ya existe uno para esta fecha.'})
    except Exception as e:
        return JsonResponse({'success': False, 'error': f'Error al guardar el Corte Z: {str(e)}'})


@login_required
def historial_cortes_z_ajax(request):
    from preferencias.permissions import user_has_sales_permission
    if not user_has_sales_permission(request, 'cortes_de_caja', 'ver'):
        return JsonResponse({'success': False, 'error': 'No tienes permisos para ver el historial.'})

    empresa_actual = get_empresa_actual(request)
    if not empresa_actual:
        return JsonResponse({'success': False, 'error': 'Empresa no configurada.'})

    cortes = CorteZ.objects.filter(empresa=empresa_actual).order_by('-fecha')
    data = []
    for c in cortes:
        # Obtener los nombres de las cajas incluidas en este corte z
        cajas_nombres = list(c.sesiones_corte.values_list('caja_pos__nombre', flat=True))
        data.append({
            'id': c.id,
            'fecha': c.fecha.strftime('%Y-%m-%d'),
            'fecha_formateada': c.fecha.strftime('%d/%m/%Y'),
            'fecha_creacion': c.fecha_creacion.strftime('%d/%m/%Y %H:%M'),
            'usuario': c.usuario.username.split('@')[0],
            'total_efectivo': float(c.total_efectivo),
            'total_tarjeta': float(c.total_tarjeta),
            'total_transferencia': float(c.total_transferencia),
            'total_credito': float(c.total_credito),
            'total_ventas': float(c.total_ventas),
            'monto_inicial': float(c.monto_inicial),
            'monto_final_efectivo': float(c.monto_final_efectivo),
            'cajas': ", ".join(cajas_nombres) if cajas_nombres else "Ninguna"
        })

    return JsonResponse({'success': True, 'cortes': data})


@login_required
def imprimir_corte_z_ticket(request, corte_z_id):
    from preferencias.permissions import user_has_sales_permission
    if not user_has_sales_permission(request, 'cortes_de_caja', 'imprimir_articulo'):
        from django.http import HttpResponseForbidden
        return HttpResponseForbidden("No tienes permisos para imprimir este corte.")

    from django.db.models import Sum
    from tesoreria.models import PagoPedido
    from decimal import Decimal
    from django.http import Http404
    
    empresa_actual = get_empresa_actual(request)
    if not empresa_actual:
        from django.http import HttpResponseForbidden
        return HttpResponseForbidden("Empresa no configurada.")
        
    try:
        corte_z = CorteZ.objects.get(id=corte_z_id, empresa=empresa_actual)
    except CorteZ.DoesNotExist:
        raise Http404("El Corte Z no existe o no pertenece a la empresa.")
        
    # Obtener todas las sesiones vinculadas
    sesiones = corte_z.sesiones_corte.all()
    
    # Consolidar detalles de productos de todas las sesiones de este Corte Z
    from pedidos.models import DetallePedido, Pedido
    detalles = DetallePedido.objects.filter(pedido__sesion_caja__in=sesiones).exclude(pedido__estado='cancelado')
    
    session_subtotal = Decimal('0.00')
    session_iva = Decimal('0.00')
    session_total = Decimal('0.00')
    for d in detalles:
        session_subtotal += d.subtotal
        session_iva += d.iva_monto
        session_total += d.total

    pedidos_sesion = Pedido.objects.filter(sesion_caja__in=sesiones).exclude(estado='cancelado')

    # Calcular descuentos aplicados en las sesiones
    total_descuentos = Decimal('0.00')
    for ped in pedidos_sesion:
        if ped.notas:
            try:
                import json
                notas_data = json.loads(ped.notas)
                if isinstance(notas_data, dict):
                    total_descuentos += Decimal(str(notas_data.get('descuento_monto', 0.00)))
            except Exception:
                pass
    original_subtotal = session_subtotal + total_descuentos

    # Calcular desglose de subtotales, IVAs y totales por forma de pago
    subtotal_efectivo = Decimal('0.00')
    iva_efectivo = Decimal('0.00')
    total_efectivo = Decimal('0.00')
    
    subtotal_tarjeta = Decimal('0.00')
    iva_tarjeta = Decimal('0.00')
    total_tarjeta = Decimal('0.00')
    
    subtotal_transferencia = Decimal('0.00')
    iva_transferencia = Decimal('0.00')
    total_transferencia = Decimal('0.00')
    
    subtotal_credito = Decimal('0.00')
    iva_credito = Decimal('0.00')
    total_credito = Decimal('0.00')
    
    for ped in pedidos_sesion:
        ped_subtotal = Decimal('0.00')
        ped_iva = Decimal('0.00')
        ped_total = Decimal('0.00')
        for d in ped.detalles.all():
            ped_subtotal += d.subtotal
            ped_iva += d.iva_monto
            ped_total += d.total
            
        pagos_pedido = PagoPedido.objects.filter(pedido=ped, estado='aplicado')
        ped_pagado_efectivo = sum(p.monto_mxn for p in pagos_pedido.filter(forma_pago='efectivo')) or Decimal('0.00')
        ped_pagado_tarjeta = sum(p.monto_mxn for p in pagos_pedido.filter(forma_pago__in=['tarjeta_debito', 'tarjeta_credito'])) or Decimal('0.00')
        ped_pagado_transferencia = sum(p.monto_mxn for p in pagos_pedido.filter(forma_pago='transferencia')) or Decimal('0.00')
        
        from clientes.models import Credito
        ped_pagado_credito = Credito.objects.filter(pedido=ped).aggregate(Sum('monto_total'))['monto_total__sum'] or Decimal('0.00')
        
        ped_mapped_total = ped_pagado_efectivo + ped_pagado_tarjeta + ped_pagado_transferencia + ped_pagado_credito
        
        if ped_mapped_total > 0:
            if ped_pagado_efectivo > 0:
                prop = ped_pagado_efectivo / ped_mapped_total
                subtotal_efectivo += ped_subtotal * prop
                iva_efectivo += ped_iva * prop
                total_efectivo += ped_total * prop
            if ped_pagado_tarjeta > 0:
                prop = ped_pagado_tarjeta / ped_mapped_total
                subtotal_tarjeta += ped_subtotal * prop
                iva_tarjeta += ped_iva * prop
                total_tarjeta += ped_total * prop
            if ped_pagado_transferencia > 0:
                prop = ped_pagado_transferencia / ped_mapped_total
                subtotal_transferencia += ped_subtotal * prop
                iva_transferencia += ped_iva * prop
                total_transferencia += ped_total * prop
            if ped_pagado_credito > 0:
                prop = ped_pagado_credito / ped_mapped_total
                subtotal_credito += ped_subtotal * prop
                iva_credito += ped_iva * prop
                total_credito += ped_total * prop
    
    from tesoreria.models import Egreso
    retiros_qs = Egreso.objects.filter(sesion_caja__in=sesiones, estado='aplicado').select_related('proveedor', 'sesion_caja__caja_pos').order_by('fecha_registro', 'id')
    total_retiros = retiros_qs.aggregate(Sum('monto_mxn'))['monto_mxn__sum'] or Decimal('0.00')

    efectivo_estimado = corte_z.monto_inicial + corte_z.total_efectivo - total_retiros
    monto_final = corte_z.monto_final_efectivo
    diferencia = monto_final - efectivo_estimado

    # Agrupar productos vendidos
    incluir_articulos = request.GET.get('incluir_articulos') == 'true'
    articulos_data = []
    if incluir_articulos:
        from collections import defaultdict
        items_map = defaultdict(lambda: {
            'nombre': '',
            'cantidad': 0,
            'total': Decimal('0.00')
        })
        for d in detalles:
            prod_id = d.producto.id
            items_map[prod_id]['nombre'] = d.producto.nombre
            items_map[prod_id]['cantidad'] += d.cantidad_solicitada
            items_map[prod_id]['total'] += d.total
            
        for prod_id, info in items_map.items():
            articulos_data.append({
                'nombre': info['nombre'],
                'cantidad': info['cantidad'],
                'total': info['total']
            })
        articulos_data.sort(key=lambda x: x['cantidad'], reverse=True)
        
    context = {
        'corte_z': corte_z,
        'sesiones': sesiones,
        'ventas_efectivo': corte_z.total_efectivo,
        'ventas_tarjeta': corte_z.total_tarjeta,
        'ventas_transferencia': corte_z.total_transferencia,
        'ventas_credito': corte_z.total_credito,
        'total_ventas': corte_z.total_ventas,
        'retiros': retiros_qs,
        'total_retiros': total_retiros,
        'efectivo_estimado': efectivo_estimado,
        'monto_final': monto_final,
        'diferencia': diferencia,
        'empresa': empresa_actual,
        'session_subtotal': session_subtotal,
        'session_iva': session_iva,
        'session_total': session_total,
        'total_descuentos': total_descuentos,
        'original_subtotal': original_subtotal,
        'subtotal_efectivo': subtotal_efectivo,
        'iva_efectivo': iva_efectivo,
        'total_efectivo_pagos': total_efectivo,
        'subtotal_tarjeta': subtotal_tarjeta,
        'iva_tarjeta': iva_tarjeta,
        'total_tarjeta_pagos': total_tarjeta,
        'subtotal_transferencia': subtotal_transferencia,
        'iva_transferencia': iva_transferencia,
        'total_transferencia_pagos': total_transferencia,
        'subtotal_credito': subtotal_credito,
        'iva_credito': iva_credito,
        'total_credito_pagos': total_credito,
        'incluir_articulos': incluir_articulos,
        'articulos': articulos_data
    }
    
    return render(request, 'ventas/ticket_corte_z.html', context)


@login_required
def imprimir_pedido_ticket(request, pedido_id):
    """Genera la vista para la impresión del ticket de venta del Pedido (Formato térmico 80mm)"""
    import json
    from decimal import Decimal
    from pedidos.models import Pedido
    
    empresa_actual = get_empresa_actual(request)
    pedido = get_object_or_404(Pedido, id=pedido_id, empresa=empresa_actual)
    
    # Limpiar nombre del vendedor (quitar @empresa si es necesario)
    vendedor_nombre = pedido.vendedor.get_full_name()
    if not vendedor_nombre:
        vendedor_nombre = pedido.vendedor.username.split('@')[0]
        
    items_preparados = []
    for d in pedido.detalles.all():
        mods = []
        u_medida = d.producto.get_unidad_medida_display() or d.producto.unidad_medida or 'Pz'
        if d.modificadores_json:
            try:
                mods_raw = json.loads(d.modificadores_json)
                if isinstance(mods_raw, dict):
                    mods_list = mods_raw.get('modificadores', [])
                    if mods_raw.get('unidad_medida'):
                        u_medida = mods_raw['unidad_medida']
                else:
                    mods_list = mods_raw
                for m in mods_list:
                    tipo_lbl = "Extra" if m.get('tipo') == 'extra' else "Sin"
                    nombre = m.get('nombre', '')
                    mods.append(f"{tipo_lbl} {nombre}")
            except Exception:
                pass
        items_preparados.append({
            'detalle': d,
            'nombre_producto': d.producto.nombre,
            'cantidad': d.cantidad_solicitada,
            'unidad_medida': u_medida,
            'precio_unitario': d.precio_unitario,
            'subtotal': d.subtotal,
            'modificadores': mods
        })
        
    pagos_data = []
    for p in pedido.pagos.filter(estado='aplicado'):
        pagos_data.append({
            'monto': p.monto,
            'metodo': p.caja_banco.nombre if p.caja_banco else 'Efectivo',
            'fecha': p.fecha_registro
        })
        
    context = {
        'pedido': pedido,
        'empresa': empresa_actual,
        'vendedor_nombre': vendedor_nombre,
        'items': items_preparados,
        'pagos': pagos_data
    }
    return render(request, 'ventas/ticket_pedido.html', context)

@login_required(login_url='/login/')
@require_POST
def api_devolucion_pedido(request, pedido_id):
    from preferencias.permissions import user_has_sales_permission
    if not (user_has_sales_permission(request, 'cortes_de_caja', 'hacer_corte') or user_has_sales_permission(request, 'punto_de_venta', 'ver')):
        return JsonResponse({'success': False, 'error': 'No tienes permisos para procesar devoluciones.'}, status=403)
    from django.db import transaction
    from django.db.models import Sum, Q
    from django.utils import timezone
    from decimal import Decimal
    from pedidos.models import Pedido
    from tesoreria.models import PagoPedido, Ingreso
    from clientes.models import Credito
    from core.models import Transaccion
    from notificaciones.utils import crear_notificacion
    from django.shortcuts import get_object_or_404
    
    empresa_actual = get_empresa_actual(request)
    if not empresa_actual:
        return JsonResponse({'success': False, 'error': 'Empresa no encontrada.'})
        
    try:
        pedido = get_object_or_404(Pedido, id=pedido_id, empresa=empresa_actual)
        if pedido.estado == 'cancelado':
            return JsonResponse({'success': False, 'error': 'Este pedido ya está cancelado/devuelto.'})
            
        with transaction.atomic():
            # 1. Cancelar pagos e ingresos
            pagos = PagoPedido.objects.filter(pedido=pedido, estado='aplicado')
            monto_efectivo_devuelto = pagos.filter(forma_pago='efectivo').aggregate(Sum('monto_mxn'))['monto_mxn__sum'] or Decimal('0.00')
            for pago in pagos:
                pago.estado = 'cancelado'
                pago.motivo_cancelacion = 'Devolución de Pedido'
                pago.save()
                
                # Cancelar ingresos correspondientes en tesorería
                Ingreso.objects.filter(pago_pedido=pago, empresa=empresa_actual).update(
                    estado='cancelado',
                    motivo_cancelacion='Devolución de Pedido'
                )
                
            # Manejo no destructivo de créditos asociados (preservar registro y auditoría histórica)
            creditos = Credito.objects.filter(pedido=pedido, empresa=empresa_actual)
            for cred in creditos:
                cred.saldo = Decimal('0.00')
                cred.save()
            
            # 2. Cancelar pedido y partidas
            pedido.estado = 'cancelado'
            pedido.save()
            
            for det in pedido.detalles.all():
                det.cantidad_entregada = 0
                det.estado_linea = 'pendiente'
                det.save()
                
            # Cancelar órdenes de venta (OS) y envío
            ordenes = pedido.ordenes_venta.all()
            folios_ordenes = []
            for orden in ordenes:
                orden.estado = 'cancelado'
                orden.estado_entrega = 'cancelado'
                orden.save()
                folios_ordenes.append(orden.folio_display)
                
            # 3. Regresar producto al almacén (revertir transacciones)
            query_ref = Q(referencia__in=folios_ordenes) | Q(referencia__contains=f"Pedido #{pedido.id}")
            transacciones = Transaccion.objects.filter(
                query_ref,
                empresa=empresa_actual
            ).exclude(referencia__startswith="Autoproducción POS")
            
            for trans in transacciones:
                cant_revertir = abs(trans.cantidad)
                if cant_revertir <= 0:
                    continue
                Transaccion.objects.create(
                    producto=trans.producto,
                    almacen=trans.almacen,
                    tipo='ajuste',
                    cantidad=cant_revertir,
                    total=abs(trans.total),
                    empresa=empresa_actual,
                    usuario=request.user,
                    referencia=f"Devolución Pedido #{pedido.id}",
                    lote=trans.lote,
                    serie=trans.serie,
                    extras_data=trans.extras_data,
                    estado='recibida'
                )
                if trans.extras_data:
                    from recepciones.models import DetalleRecepcionExtra
                    for item in trans.extras_data:
                        eid = item.get('id')
                        qty_ret = int(item.get('qty', 1))
                        if qty_ret <= 0:
                            continue
                        try:
                            extra = DetalleRecepcionExtra.objects.get(id=eid)
                            if extra.tipo == 'serie':
                                extra.almacen = trans.almacen
                                extra.save()
                            else:
                                extra.cantidad_lote = (extra.cantidad_lote or 0) + qty_ret
                                extra.save()
                        except DetalleRecepcionExtra.DoesNotExist:
                            pass
                
            # 4. Actualizar totales de la sesión de caja y registrar reembolso si aplica
            sesion = pedido.sesion_caja
            from tesoreria.models import Egreso
            from ventas.models import SesionCajaPOS
            
            # Sesión activa del cajero actual (por si la venta original era de un turno anterior ya cerrado)
            sesion_actual_abierta = SesionCajaPOS.objects.filter(
                caja_pos__empresa=empresa_actual,
                usuario=request.user,
                estado='abierta'
            ).first()

            # Si la sesión original ya estaba cerrada y se devuelve dinero en efectivo físicamente:
            if sesion and sesion.estado == 'cerrada' and sesion_actual_abierta and monto_efectivo_devuelto > 0:
                caja_banco_ef = sesion_actual_abierta.caja_pos.caja_efectivo
                Egreso.objects.create(
                    empresa=empresa_actual,
                    fecha=timezone.now().date(),
                    concepto=f"Reembolso devolución en efectivo - Pedido PED-{pedido.id:04d}",
                    monto=monto_efectivo_devuelto,
                    monto_mxn=monto_efectivo_devuelto,
                    moneda=caja_banco_ef.moneda,
                    forma_pago='efectivo',
                    caja_banco=caja_banco_ef,
                    sesion_caja=sesion_actual_abierta,
                    sucursal=sesion_actual_abierta.caja_pos.sucursal,
                    estado='aplicado',
                    referencia=f"DEV-PED-{pedido.id:04d}"
                )

            # Recalcular totales de la sesión de caja del pedido
            if sesion:
                pagos_restantes = PagoPedido.objects.filter(pedido__sesion_caja=sesion, estado='aplicado').exclude(pedido__estado='cancelado')
                sesion.total_ventas_efectivo = pagos_restantes.filter(forma_pago='efectivo').aggregate(Sum('monto_mxn'))['monto_mxn__sum'] or Decimal('0.00')
                sesion.total_ventas_tarjeta = pagos_restantes.filter(forma_pago__in=['tarjeta_debito', 'tarjeta_credito']).aggregate(Sum('monto_mxn'))['monto_mxn__sum'] or Decimal('0.00')
                sesion.total_ventas_transferencia = pagos_restantes.filter(forma_pago='transferencia').aggregate(Sum('monto_mxn'))['monto_mxn__sum'] or Decimal('0.00')
                
                from clientes.models import Credito
                sesion.total_ventas_credito = Credito.objects.filter(pedido__sesion_caja=sesion).exclude(pedido__estado='cancelado').aggregate(Sum('monto_total'))['monto_total__sum'] or Decimal('0.00')
                sesion.save()

                # Sincronizar Corte Z si la sesión ya formaba parte de uno
                if sesion.corte_z:
                    cz = sesion.corte_z
                    cz.total_efectivo = cz.sesiones_corte.aggregate(Sum('total_ventas_efectivo'))['total_ventas_efectivo__sum'] or Decimal('0.00')
                    cz.total_tarjeta = cz.sesiones_corte.aggregate(Sum('total_ventas_tarjeta'))['total_ventas_tarjeta__sum'] or Decimal('0.00')
                    cz.total_transferencia = cz.sesiones_corte.aggregate(Sum('total_ventas_transferencia'))['total_ventas_transferencia__sum'] or Decimal('0.00')
                    cz.total_credito = cz.sesiones_corte.aggregate(Sum('total_ventas_credito'))['total_ventas_credito__sum'] or Decimal('0.00')
                    cz.total_ventas = cz.total_efectivo + cz.total_tarjeta + cz.total_transferencia + cz.total_credito
                    cz.save()
                
            # 5. Notificación del sistema
            crear_notificacion(
                empresa=empresa_actual,
                mensaje=f"Se ha procesado la DEVOLUCIÓN del Pedido PED-{pedido.id:04d} por ${pedido.total_pedido:,.2f}.",
                actor=request.user,
                propietario=pedido.vendedor
            )
            
        return JsonResponse({'success': True, 'message': 'Devolución procesada correctamente.'})
    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)})

@login_required(login_url='/login/')
@require_POST
def api_devolucion_partida(request, detalle_id):
    from preferencias.permissions import user_has_sales_permission
    if not (user_has_sales_permission(request, 'cortes_de_caja', 'hacer_corte') or user_has_sales_permission(request, 'punto_de_venta', 'ver')):
        return JsonResponse({'success': False, 'error': 'No tienes permisos para procesar devoluciones.'}, status=403)
    from django.db import transaction
    from django.db.models import Sum
    from django.shortcuts import get_object_or_404
    from decimal import Decimal
    from pedidos.models import DetallePedido
    from core.models import Transaccion
    from tesoreria.models import PagoPedido
    from clientes.models import Credito
    from ventas.models import DetalleOrdenVenta
    from notificaciones.utils import crear_notificacion
    
    empresa_actual = get_empresa_actual(request)
    if not empresa_actual:
        return JsonResponse({'success': False, 'error': 'Empresa no encontrada.'})
        
    try:
        detalle = get_object_or_404(DetallePedido, id=detalle_id, pedido__empresa=empresa_actual)
        pedido = detalle.pedido
        
        if pedido.estado == 'cancelado':
            return JsonResponse({'success': False, 'error': 'El pedido al que pertenece esta partida ya está cancelado/devuelto.'})
            
        import json
        cant_a_devolver = 0
        if request.body:
            try:
                body = json.loads(request.body)
                cant_a_devolver = int(body.get('cantidad', 0))
            except Exception:
                pass
        if not cant_a_devolver:
            cant_a_devolver = int(request.POST.get('cantidad', 0))
            
        if cant_a_devolver <= 0:
            return JsonResponse({'success': False, 'error': 'La cantidad a devolver debe ser mayor a 0.'})
            
        if cant_a_devolver > detalle.cantidad_solicitada:
            return JsonResponse({'success': False, 'error': f'No puedes devolver más de la cantidad solicitada actual ({detalle.cantidad_solicitada}).'})
            
        with transaction.atomic():
            # Precio unitario con IVA (monto total original / cantidad_solicitada original)
            precio_unitario_con_iva = detalle.total / Decimal(str(detalle.cantidad_solicitada))
            monto_reembolso = precio_unitario_con_iva * Decimal(str(cant_a_devolver))
            
            # 1. Regresar producto al almacén
            from django.db.models import Q
            folios_ordenes = [o.folio_display for o in pedido.ordenes_venta.all()]
            original_trans = Transaccion.objects.filter(
                Q(referencia__in=folios_ordenes) | Q(referencia__contains=f"Pedido #{pedido.id}"),
                producto=detalle.producto,
                tipo='venta',
                empresa=empresa_actual
            ).first()
            
            almacen = None
            extras_to_return = []
            if original_trans:
                almacen = original_trans.almacen
                nuevos_extras_orig = []
                if original_trans.extras_data:
                    remaining_to_return = cant_a_devolver
                    for item in original_trans.extras_data:
                        eid = item.get('id')
                        qty_used = int(item.get('qty', 1))
                        if remaining_to_return > 0 and qty_used > 0:
                            qty_to_ret = min(remaining_to_return, qty_used)
                            extras_to_return.append({'id': eid, 'qty': qty_to_ret, 'lote': item.get('lote')})
                            remaining_to_return -= qty_to_ret
                            restante_item = qty_used - qty_to_ret
                            if restante_item > 0:
                                nuevos_extras_orig.append({**item, 'qty': restante_item})
                        else:
                            nuevos_extras_orig.append(item)
                nueva_cant_trans = (
                    min(0, original_trans.cantidad + cant_a_devolver)
                    if original_trans.cantidad < 0
                    else max(0, original_trans.cantidad - cant_a_devolver)
                )
                Transaccion.objects.filter(id=original_trans.id).update(
                    cantidad=nueva_cant_trans,
                    extras_data=nuevos_extras_orig
                )
            else:
                from almacenes.models import Almacen
                almacen = Almacen.objects.filter(sucursal=pedido.sucursal, empresa=empresa_actual).first()
                if not almacen:
                    almacen = Almacen.objects.filter(empresa=empresa_actual).first()
            
            if not almacen:
                return JsonResponse({'success': False, 'error': 'No se encontró un almacén válido para devolver los productos.'})
                
            # Crear transacción de ajuste positivo
            trans_ref = f"Devolución Partida PED-{pedido.id:04d}"
            lotes_devueltos_str = ", ".join(dict.fromkeys([str(i.get('lote')) for i in extras_to_return if i.get('lote')])) if extras_to_return else None
            Transaccion.objects.create(
                producto=detalle.producto,
                almacen=almacen,
                tipo='ajuste',
                cantidad=cant_a_devolver,
                total=Decimal(str(cant_a_devolver)) * detalle.precio_unitario,
                empresa=empresa_actual,
                usuario=request.user,
                referencia=trans_ref,
                lote=lotes_devueltos_str,
                extras_data=extras_to_return if extras_to_return else None,
                estado='recibida'
            )
            
            # Devolver lotes/series a su estado anterior si aplica
            if extras_to_return:
                from recepciones.models import DetalleRecepcionExtra
                for item in extras_to_return:
                    eid = item.get('id')
                    qty = int(item.get('qty', 1))
                    try:
                        extra = DetalleRecepcionExtra.objects.get(id=eid)
                        if extra.tipo == 'serie':
                            extra.almacen = almacen
                            extra.save()
                        else:
                            extra.cantidad_lote = (extra.cantidad_lote or 0) + qty
                            extra.save()
                    except DetalleRecepcionExtra.DoesNotExist:
                        pass
                        
            # 2. Actualizar DetallePedido
            detalle.cantidad_solicitada -= cant_a_devolver
            detalle.cantidad_entregada = max(0, detalle.cantidad_entregada - cant_a_devolver)
            if detalle.cantidad_solicitada == 0:
                detalle.estado_linea = 'pendiente'
            detalle.save()
            
            # 3. Actualizar DetalleOrdenVenta
            detalles_ov = DetalleOrdenVenta.objects.filter(
                orden_venta__pedido_origen=pedido,
                producto=detalle.producto,
                orden_venta__estado='surtido'
            )
            remaining_to_deduct = cant_a_devolver
            for dov in detalles_ov:
                if remaining_to_deduct <= 0:
                    break
                if dov.cantidad > remaining_to_deduct:
                    dov.cantidad -= remaining_to_deduct
                    dov.save()
                    remaining_to_deduct = 0
                else:
                    remaining_to_deduct -= dov.cantidad
                    dov.delete()
                    
            for orden in pedido.ordenes_venta.all():
                if not orden.detalles.exists():
                    orden.estado = 'cancelado'
                    orden.estado_entrega = 'cancelado'
                    orden.save()
                    
            # 4. Cancelación total si ya no quedan artículos solicitados
            all_details_zero = not pedido.detalles.exclude(cantidad_solicitada=0).exists()
            if all_details_zero:
                pedido.estado = 'cancelado'
                pedido.save()
                
                for orden in pedido.ordenes_venta.all():
                    if orden.estado != 'cancelado':
                        orden.estado = 'cancelado'
                        orden.estado_entrega = 'cancelado'
                        orden.save()
                        
            # 5. Ajustar Crédito primero de forma no destructiva (si hay saldo de crédito pendiente, reducir deuda antes de reembolsar efectivo)
            monto_ajuste_credito = Decimal('0.00')
            creditos = Credito.objects.filter(pedido=pedido, empresa=empresa_actual)
            reembolso_a_credito_restante = monto_reembolso
            for cred in creditos:
                if cred.saldo > 0 and reembolso_a_credito_restante > 0:
                    rebaja = min(cred.saldo, reembolso_a_credito_restante)
                    cred.saldo -= rebaja
                    cred.monto_total = max(Decimal('0.00'), cred.monto_total - rebaja)
                    reembolso_a_credito_restante -= rebaja
                    monto_ajuste_credito += rebaja
                cred.save()

            # 6. Descontar el remanente de los pagos aplicados (reembolso en efectivo/tarjeta/transferencia)
            monto_efectivo_reembolsado = Decimal('0.00')
            reembolso_pendiente = monto_reembolso - monto_ajuste_credito
            if reembolso_pendiente > 0:
                pagos = PagoPedido.objects.filter(pedido=pedido, estado='aplicado').order_by('-id')
                for p in pagos:
                    if reembolso_pendiente <= 0:
                        break
                    deduccion = min(p.monto, reembolso_pendiente)
                    if p.forma_pago == 'efectivo':
                        monto_efectivo_reembolsado += deduccion * p.tipo_cambio

                    if p.monto >= reembolso_pendiente:
                        p.monto -= reembolso_pendiente
                        p.monto_mxn -= reembolso_pendiente * p.tipo_cambio
                        if p.monto == 0:
                            p.estado = 'cancelado'
                            p.motivo_cancelacion = f'Devolución de partida {detalle.producto.nombre}'
                        p.save()
                        
                        try:
                            ing = p.ingreso_vinc
                            if ing:
                                ing.monto = p.monto
                                ing.monto_mxn = p.monto_mxn
                                if ing.monto == 0:
                                    ing.estado = 'cancelado'
                                    ing.motivo_cancelacion = f'Devolución de partida {detalle.producto.nombre}'
                                ing.save()
                        except Exception:
                            pass
                        reembolso_pendiente = Decimal('0.00')
                    else:
                        reembolso_pendiente -= p.monto
                        p.monto = Decimal('0.00')
                        p.monto_mxn = Decimal('0.00')
                        p.estado = 'cancelado'
                        p.motivo_cancelacion = f'Devolución de partida {detalle.producto.nombre}'
                        p.save()
                        
                        try:
                            ing = p.ingreso_vinc
                            if ing:
                                ing.monto = Decimal('0.00')
                                ing.monto_mxn = Decimal('0.00')
                                ing.estado = 'cancelado'
                                ing.motivo_cancelacion = f'Devolución de partida {detalle.producto.nombre}'
                                ing.save()
                        except Exception:
                            pass
                    
            # 7. Actualizar totales de la sesión de caja y registrar reembolso si aplica
            sesion = pedido.sesion_caja
            from tesoreria.models import Egreso
            from ventas.models import SesionCajaPOS
            sesion_actual_abierta = SesionCajaPOS.objects.filter(
                caja_pos__empresa=empresa_actual,
                usuario=request.user,
                estado='abierta'
            ).first()

            # Si la sesión original ya estaba cerrada y se devuelve dinero en efectivo físicamente:
            if sesion and sesion.estado == 'cerrada' and sesion_actual_abierta and monto_efectivo_reembolsado > 0:
                caja_banco_ef = sesion_actual_abierta.caja_pos.caja_efectivo
                Egreso.objects.create(
                    empresa=empresa_actual,
                    fecha=timezone.now().date(),
                    concepto=f"Reembolso por devolución parcial {detalle.producto.nombre} - Pedido PED-{pedido.id:04d}",
                    monto=monto_efectivo_reembolsado,
                    monto_mxn=monto_efectivo_reembolsado,
                    moneda=caja_banco_ef.moneda,
                    forma_pago='efectivo',
                    caja_banco=caja_banco_ef,
                    sesion_caja=sesion_actual_abierta,
                    sucursal=sesion_actual_abierta.caja_pos.sucursal,
                    estado='aplicado',
                    referencia=f"DEV-PAR-{detalle.id:04d}"
                )

            if sesion:
                pagos_restantes = PagoPedido.objects.filter(pedido__sesion_caja=sesion, estado='aplicado').exclude(pedido__estado='cancelado')
                sesion.total_ventas_efectivo = pagos_restantes.filter(forma_pago='efectivo').aggregate(Sum('monto_mxn'))['monto_mxn__sum'] or Decimal('0.00')
                sesion.total_ventas_tarjeta = pagos_restantes.filter(forma_pago__in=['tarjeta_debito', 'tarjeta_credito']).aggregate(Sum('monto_mxn'))['monto_mxn__sum'] or Decimal('0.00')
                sesion.total_ventas_transferencia = pagos_restantes.filter(forma_pago='transferencia').aggregate(Sum('monto_mxn'))['monto_mxn__sum'] or Decimal('0.00')
                
                sesion.total_ventas_credito = Credito.objects.filter(pedido__sesion_caja=sesion).exclude(pedido__estado='cancelado').aggregate(Sum('monto_total'))['monto_total__sum'] or Decimal('0.00')
                sesion.save()

                if sesion.corte_z:
                    cz = sesion.corte_z
                    cz.total_efectivo = cz.sesiones_corte.aggregate(Sum('total_ventas_efectivo'))['total_ventas_efectivo__sum'] or Decimal('0.00')
                    cz.total_tarjeta = cz.sesiones_corte.aggregate(Sum('total_ventas_tarjeta'))['total_ventas_tarjeta__sum'] or Decimal('0.00')
                    cz.total_transferencia = cz.sesiones_corte.aggregate(Sum('total_ventas_transferencia'))['total_ventas_transferencia__sum'] or Decimal('0.00')
                    cz.total_credito = cz.sesiones_corte.aggregate(Sum('total_ventas_credito'))['total_ventas_credito__sum'] or Decimal('0.00')
                    cz.total_ventas = cz.total_efectivo + cz.total_tarjeta + cz.total_transferencia + cz.total_credito
                    cz.save()
                
            # 8. Notificar
            crear_notificacion(
                empresa=empresa_actual,
                mensaje=f"Se ha procesado la devolución de {cant_a_devolver} unidades del producto {detalle.producto.nombre} en el Pedido PED-{pedido.id:04d} por ${monto_reembolso:,.2f}.",
                actor=request.user,
                propietario=pedido.vendedor
            )
            
        return JsonResponse({'success': True, 'message': 'Devolución de partida procesada correctamente.'})
    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)})


# ==========================================
# MÓDULO DE REPORTES DE VENTAS
# ==========================================

def _calcular_datos_reporte_ventas(request, empresa_actual):
    from decimal import Decimal
    from datetime import datetime, timedelta
    from collections import defaultdict
    import json
    from django.utils import timezone
    from pedidos.models import Pedido
    from tesoreria.models import PagoPedido
    from clientes.models import Credito

    today = timezone.localdate()
    periodo = request.GET.get('periodo', 'este_mes')
    fecha_inicio_str = request.GET.get('fecha_inicio', '').strip()
    fecha_fin_str = request.GET.get('fecha_fin', '').strip()

    if periodo == 'hoy':
        fecha_inicio = today
        fecha_fin = today
    elif periodo == 'ayer':
        fecha_inicio = today - timedelta(days=1)
        fecha_fin = today - timedelta(days=1)
    elif periodo == 'esta_semana':
        fecha_inicio = today - timedelta(days=today.weekday())
        fecha_fin = today
    elif periodo == 'este_mes':
        fecha_inicio = today.replace(day=1)
        fecha_fin = today
    elif periodo == 'mes_pasado':
        primer_dia_este_mes = today.replace(day=1)
        ultimo_dia_mes_pasado = primer_dia_este_mes - timedelta(days=1)
        fecha_inicio = ultimo_dia_mes_pasado.replace(day=1)
        fecha_fin = ultimo_dia_mes_pasado
    elif periodo == 'anio_actual':
        fecha_inicio = today.replace(month=1, day=1)
        fecha_fin = today
    elif periodo == 'personalizado' or (fecha_inicio_str and fecha_fin_str):
        periodo = 'personalizado'
        try:
            fecha_inicio = datetime.strptime(fecha_inicio_str, '%Y-%m-%d').date()
        except Exception:
            fecha_inicio = today.replace(day=1)
        try:
            fecha_fin = datetime.strptime(fecha_fin_str, '%Y-%m-%d').date()
        except Exception:
            fecha_fin = today
    else:
        periodo = 'este_mes'
        fecha_inicio = today.replace(day=1)
        fecha_fin = today

    pedidos_qs = Pedido.objects.filter(
        empresa=empresa_actual,
        fecha_creacion__date__gte=fecha_inicio,
        fecha_creacion__date__lte=fecha_fin
    ).select_related('cliente', 'vendedor', 'sucursal', 'sesion_caja')

    sucursal_id = request.GET.get('sucursal_id', '')
    if sucursal_id and sucursal_id != 'todas':
        try:
            pedidos_qs = pedidos_qs.filter(sucursal_id=int(sucursal_id))
        except Exception:
            pass

    vendedor_id = request.GET.get('vendedor_id', '')
    if vendedor_id and vendedor_id != 'todos':
        try:
            pedidos_qs = pedidos_qs.filter(vendedor_id=int(vendedor_id))
        except Exception:
            pass

    canal = request.GET.get('canal', 'todos')
    if canal == 'pos':
        pedidos_qs = pedidos_qs.filter(Q(canal__iexact='pos') | Q(sesion_caja__isnull=False))
    elif canal == 'ecommerce':
        pedidos_qs = pedidos_qs.filter(Q(canal__iexact='ecommerce') | Q(notas__icontains='Ecommerce'))
    elif canal in ['mostrador', 'pedidos']:
        pedidos_qs = pedidos_qs.filter(
            (Q(canal__iexact='pedidos') | Q(canal__isnull=True)) & 
            Q(sesion_caja__isnull=True) & 
            ~Q(notas__icontains='Ecommerce')
        )

    estado = request.GET.get('estado', 'validas')
    if estado == 'canceladas':
        pedidos_qs = pedidos_qs.filter(estado='cancelado')

    forma_pago_filtro = request.GET.get('forma_pago', 'todas')
    if forma_pago_filtro and forma_pago_filtro != 'todas':
        if forma_pago_filtro == 'credito':
            pedidos_qs = pedidos_qs.filter(creditos__isnull=False).distinct()
        elif forma_pago_filtro == 'tarjeta':
            pedidos_qs = pedidos_qs.filter(pagos__forma_pago__in=['tarjeta_debito', 'tarjeta_credito'], pagos__estado='aplicado').distinct()
        else:
            pedidos_qs = pedidos_qs.filter(pagos__forma_pago=forma_pago_filtro, pagos__estado='aplicado').distinct()

    pedidos_qs = pedidos_qs.prefetch_related(
        'detalles__producto',
        'pagos',
        'creditos'
    ).order_by('-fecha_creacion')

    total_pedidos = pedidos_qs.exclude(estado='cancelado').count()
    total_subtotal = Decimal('0.00')
    total_iva = Decimal('0.00')
    total_ventas = Decimal('0.00')
    total_costo = Decimal('0.00')
    total_descuentos = Decimal('0.00')

    ventas_por_dia = defaultdict(lambda: {'total': Decimal('0.00'), 'subtotal': Decimal('0.00'), 'iva': Decimal('0.00'), 'pedidos': 0})
    ventas_por_hora = defaultdict(lambda: {'total': Decimal('0.00'), 'subtotal': Decimal('0.00'), 'iva': Decimal('0.00'), 'pedidos': 0})
    ventas_por_forma_pago = {
        'efectivo': Decimal('0.00'),
        'tarjeta': Decimal('0.00'),
        'transferencia': Decimal('0.00'),
        'credito': Decimal('0.00'),
        'otros': Decimal('0.00')
    }
    ventas_por_canal = {
        'pos': Decimal('0.00'),
        'pedidos': Decimal('0.00'),
        'ecommerce': Decimal('0.00'),
    }
    ventas_por_sucursal = defaultdict(lambda: {'nombre': '', 'total': Decimal('0.00'), 'pedidos': 0})
    ventas_por_vendedor = defaultdict(lambda: {'nombre': '', 'total': Decimal('0.00'), 'pedidos': 0, 'descuentos': Decimal('0.00'), 'devoluciones': Decimal('0.00')})
    productos_dict = defaultdict(lambda: {
        'id': None, 'nombre': '', 'clave': '', 'categoria': 'Sin Categoría', 'cantidad': 0,
        'total_venta': Decimal('0.00'), 'costo_total': Decimal('0.00'), 'utilidad': Decimal('0.00'), 'margen_pct': 0.0
    })

    creditos_otorgados = Decimal('0.00')
    creditos_saldo_pendiente = Decimal('0.00')

    pedidos_detalle_list = []

    for p in pedidos_qs:
        p_subtotal = p.calcular_subtotal
        p_iva = p.calcular_iva
        p_total = p.total_pedido
        p_fecha_local = timezone.localtime(p.fecha_creacion)
        suc_nombre = p.sucursal.nombre if p.sucursal else "Principal / General"
        suc_id = p.sucursal.id if p.sucursal else 0
        vend_nombre = p.vendedor.username.split('@')[0] if p.vendedor else "Sistema"
        vend_id = p.vendedor.id if p.vendedor else 0

        # Descuentos en notas
        desc_pedido = Decimal('0.00')
        if p.notas:
            try:
                notas_obj = json.loads(p.notas)
                if isinstance(notas_obj, dict):
                    desc_pedido = Decimal(str(notas_obj.get('descuento_monto', 0.00)))
            except Exception:
                pass

        if p.estado != 'cancelado':
            total_subtotal += p_subtotal
            total_iva += p_iva
            total_ventas += p_total
            total_descuentos += desc_pedido

            # Agrupación por día y hora (en zona horaria local)
            dia_str = p_fecha_local.strftime('%Y-%m-%d')
            hora_int = p_fecha_local.hour

            ventas_por_dia[dia_str]['total'] += p_total
            ventas_por_dia[dia_str]['subtotal'] += p_subtotal
            ventas_por_dia[dia_str]['iva'] += p_iva
            ventas_por_dia[dia_str]['pedidos'] += 1

            ventas_por_hora[hora_int]['total'] += p_total
            ventas_por_hora[hora_int]['subtotal'] += p_subtotal
            ventas_por_hora[hora_int]['iva'] += p_iva
            ventas_por_hora[hora_int]['pedidos'] += 1

            # Agrupación por Sucursal
            ventas_por_sucursal[suc_id]['nombre'] = suc_nombre
            ventas_por_sucursal[suc_id]['total'] += p_total
            ventas_por_sucursal[suc_id]['pedidos'] += 1

            # Agrupación por Canal de Venta
            c_disp = p.canal_display
            if c_disp == 'POS':
                ventas_por_canal['pos'] += p_total
            elif c_disp == 'E-commerce':
                ventas_por_canal['ecommerce'] += p_total
            else:
                ventas_por_canal['pedidos'] += p_total

            # Agrupación por Vendedor
            ventas_por_vendedor[vend_id]['nombre'] = vend_nombre
            ventas_por_vendedor[vend_id]['total'] += p_total
            ventas_por_vendedor[vend_id]['pedidos'] += 1
            ventas_por_vendedor[vend_id]['descuentos'] += desc_pedido

            # Formas de Pago
            pagos_aplicados = p.pagos.filter(estado='aplicado')
            pago_formas_str_list = []
            for pago in pagos_aplicados:
                fp = pago.forma_pago
                m_mxn = Decimal(str(pago.monto_mxn or pago.monto or 0))
                if fp == 'efectivo':
                    ventas_por_forma_pago['efectivo'] += m_mxn
                    pago_formas_str_list.append('Efectivo')
                elif fp in ['tarjeta_debito', 'tarjeta_credito']:
                    ventas_por_forma_pago['tarjeta'] += m_mxn
                    pago_formas_str_list.append('Tarjeta')
                elif fp == 'transferencia':
                    ventas_por_forma_pago['transferencia'] += m_mxn
                    pago_formas_str_list.append('Transferencia')
                elif fp == 'credito':
                    ventas_por_forma_pago['credito'] += m_mxn
                    pago_formas_str_list.append('Crédito')
                else:
                    ventas_por_forma_pago['otros'] += m_mxn
                    pago_formas_str_list.append(fp.capitalize())

            # Créditos otorgados
            for c in p.creditos.all():
                m_cred = Decimal(str(c.monto_total or 0))
                s_cred = Decimal(str(c.saldo or 0))
                creditos_otorgados += m_cred
                creditos_saldo_pendiente += s_cred
                if not any(fp.forma_pago == 'credito' for fp in pagos_aplicados):
                    ventas_por_forma_pago['credito'] += m_cred
                if 'Crédito' not in pago_formas_str_list:
                    pago_formas_str_list.append('Crédito')

            # Partidas del pedido (Productos y Costos)
            for det in p.detalles.all():
                prod = det.producto
                cant = det.cantidad_solicitada
                sub_lin = det.subtotal
                tot_lin = det.total
                costo_unit = Decimal(str(prod.costo_promedio or prod.precio_costo or 0))
                costo_lin = Decimal(str(cant)) * costo_unit
                total_costo += costo_lin

                p_item = productos_dict[prod.id]
                p_item['id'] = prod.id
                p_item['nombre'] = prod.nombre
                p_item['clave'] = prod.clave or ''
                p_item['categoria'] = str(prod.categoria) if prod.categoria else 'Sin Categoría'
                p_item['cantidad'] += cant
                p_item['total_venta'] += sub_lin
                p_item['costo_total'] += costo_lin
                p_item['utilidad'] += (sub_lin - costo_lin)
        else:
            # Para pedidos cancelados, obtener nombres de formas de pago registradas
            pago_formas_str_list = [pago.get_forma_pago_display() for pago in p.pagos.all()]

        formas_pago_display = ", ".join(dict.fromkeys(pago_formas_str_list)) if pago_formas_str_list else "Pendiente / Sin Pago"

        pedidos_detalle_list.append({
            'id': p.id,
            'folio': f"PED-{p.id:04d}",
            'fecha': p_fecha_local,
            'fecha_str': p_fecha_local.strftime('%d/%m/%Y %H:%M'),
            'cliente': str(p.cliente),
            'vendedor': vend_nombre,
            'sucursal': suc_nombre,
            'canal': p.canal_display,
            'estado': p.estado,
            'estado_display': 'Devolución' if p.estado == 'cancelado' else p.get_estado_display(),
            'formas_pago': formas_pago_display,
            'subtotal': p_subtotal,
            'descuento': desc_pedido,
            'iva': p_iva,
            'total': p_total
        })

    utilidad_bruta = max(Decimal('0.00'), total_subtotal - total_costo)
    margen_bruto_pct = (utilidad_bruta / total_subtotal * Decimal('100.00')) if total_subtotal > Decimal('0.00') else Decimal('0.00')
    ticket_promedio = (total_ventas / Decimal(str(total_pedidos))) if total_pedidos > 0 else Decimal('0.00')
    creditos_recuperados = max(Decimal('0.00'), creditos_otorgados - creditos_saldo_pendiente)

    # Calcular márgenes individuales por producto
    top_productos_list = []
    for item in productos_dict.values():
        if item['total_venta'] > Decimal('0.00'):
            item['margen_pct'] = round(float((item['utilidad'] / item['total_venta']) * Decimal('100.00')), 2)
        else:
            item['margen_pct'] = 0.0
        top_productos_list.append(item)
    top_productos_list.sort(key=lambda x: x['total_venta'], reverse=True)

    # Calcular devoluciones por vendedor en el periodo
    devoluciones_por_vendedor = defaultdict(lambda: Decimal('0.00'))
    pedidos_cancelados = Pedido.objects.filter(
        empresa=empresa_actual,
        estado='cancelado',
        fecha_creacion__date__gte=fecha_inicio,
        fecha_creacion__date__lte=fecha_fin
    ).select_related('vendedor')
    for pc in pedidos_cancelados:
        vid = pc.vendedor_id if pc.vendedor_id else 0
        devoluciones_por_vendedor[vid] += pc.total_pedido

    from core.models import Transaccion
    trans_partidas = Transaccion.objects.filter(
        empresa=empresa_actual,
        tipo='ajuste',
        referencia__startswith='Devolución Partida',
        fecha__date__gte=fecha_inicio,
        fecha__date__lte=fecha_fin
    )
    import re
    for tp in trans_partidas:
        match = re.search(r'PED-(\d+)', tp.referencia or '')
        if match:
            p_id = int(match.group(1))
            p_obj = Pedido.objects.filter(id=p_id, empresa=empresa_actual).first()
            if p_obj and p_obj.estado != 'cancelado':
                vid = p_obj.vendedor_id if p_obj.vendedor_id else 0
                monto_dev = Decimal(str(tp.total or 0))
                if p_obj.aplica_iva:
                    monto_dev = (monto_dev * Decimal('1.16')).quantize(Decimal('0.01'))
                devoluciones_por_vendedor[vid] += monto_dev

    for vid, v in ventas_por_vendedor.items():
        v['devoluciones'] = devoluciones_por_vendedor.get(vid, Decimal('0.00'))

    from django.contrib.auth.models import User
    for vid, monto_dev in devoluciones_por_vendedor.items():
        if vid not in ventas_por_vendedor and monto_dev > Decimal('0.00'):
            user_obj = User.objects.filter(id=vid).first() if vid else None
            v_name = user_obj.username.split('@')[0] if user_obj else "Sistema"
            ventas_por_vendedor[vid] = {
                'nombre': v_name,
                'total': Decimal('0.00'),
                'pedidos': 0,
                'descuentos': Decimal('0.00'),
                'devoluciones': monto_dev
            }

    # Calcular ticket promedio por vendedor
    vendedores_list = list(ventas_por_vendedor.values())
    for v in vendedores_list:
        v['ticket_promedio'] = (v['total'] / Decimal(str(v['pedidos']))) if v['pedidos'] > 0 else Decimal('0.00')
    vendedores_list.sort(key=lambda x: x['total'], reverse=True)

    sucursales_list = list(ventas_por_sucursal.values())
    sucursales_list.sort(key=lambda x: x['total'], reverse=True)

    # Preparar datos cronológicos para gráficos
    chart_dias_labels = []
    chart_dias_ventas = []
    chart_dias_pedidos = []

    if fecha_inicio == fecha_fin:
        # Modo intradía / por horas (ideal para "Hoy", "Ayer" o cualquier día seleccionado)
        horas_con_datos = [h for h, val in ventas_por_hora.items() if val['pedidos'] > 0]
        hora_min = min(horas_con_datos) if horas_con_datos else 8
        hora_max = max(horas_con_datos) if horas_con_datos else 20
        hora_inicio = min(8, hora_min)
        hora_fin = max(20, hora_max)
        if fecha_inicio == today:
            hora_fin = max(hora_fin, timezone.localtime().hour)

        for h in range(hora_inicio, min(24, hora_fin + 1)):
            chart_dias_labels.append(f"{h:02d}:00")
            val_h = ventas_por_hora.get(h, {'total': Decimal('0.00'), 'pedidos': 0})
            chart_dias_ventas.append(float(val_h['total']))
            chart_dias_pedidos.append(val_h['pedidos'])
        chart_tiempo_subtitulo = f"Ventas y tickets por hora ({fecha_inicio.strftime('%d/%m/%Y')})"
    else:
        # Modo por días (rango extendido)
        cur_d = fecha_inicio
        while cur_d <= fecha_fin:
            d_key = cur_d.strftime('%Y-%m-%d')
            chart_dias_labels.append(cur_d.strftime('%d/%m'))
            val_d = ventas_por_dia.get(d_key, {'total': Decimal('0.00'), 'pedidos': 0})
            chart_dias_ventas.append(float(val_d['total']))
            chart_dias_pedidos.append(val_d['pedidos'])
            cur_d += timedelta(days=1)
        chart_tiempo_subtitulo = f"Evolución diaria ({fecha_inicio.strftime('%d/%m/%Y')} al {fecha_fin.strftime('%d/%m/%Y')})"

    chart_pagos_labels = ['Efectivo', 'Tarjeta (Débito/Crédito)', 'Transferencia', 'Crédito', 'Otros']
    chart_pagos_data = [
        float(ventas_por_forma_pago['efectivo']),
        float(ventas_por_forma_pago['tarjeta']),
        float(ventas_por_forma_pago['transferencia']),
        float(ventas_por_forma_pago['credito']),
        float(ventas_por_forma_pago['otros'])
    ]

    chart_canales_labels = ['Punto de Venta (POS)', 'Pedidos', 'E-commerce']
    chart_canales_data = [
        float(ventas_por_canal['pos']),
        float(ventas_por_canal['pedidos']),
        float(ventas_por_canal['ecommerce'])
    ]

    chart_sucursales_labels = [s['nombre'] for s in sucursales_list]
    chart_sucursales_data = [float(s['total']) for s in sucursales_list]

    return {
        'periodo': periodo,
        'fecha_inicio': fecha_inicio,
        'fecha_fin': fecha_fin,
        'fecha_inicio_str': fecha_inicio.strftime('%Y-%m-%d'),
        'fecha_fin_str': fecha_fin.strftime('%Y-%m-%d'),
        'chart_tiempo_subtitulo': chart_tiempo_subtitulo,
        'sucursal_id': sucursal_id,
        'vendedor_id': vendedor_id,
        'forma_pago_filtro': forma_pago_filtro,
        'canal': canal,
        'estado': estado,
        # KPIs
        'total_pedidos': total_pedidos,
        'total_subtotal': total_subtotal,
        'total_descuentos': total_descuentos,
        'total_iva': total_iva,
        'total_ventas': total_ventas,
        'total_costo': total_costo,
        'utilidad_bruta': utilidad_bruta,
        'margen_bruto_pct': round(float(margen_bruto_pct), 2),
        'ticket_promedio': ticket_promedio,
        # Pagos & Crédito
        'ventas_por_forma_pago': ventas_por_forma_pago,
        'ventas_por_canal': ventas_por_canal,
        'creditos_otorgados': creditos_otorgados,
        'creditos_saldo_pendiente': creditos_saldo_pendiente,
        'creditos_recuperados': creditos_recuperados,
        # Listas agrupadas
        'top_productos': top_productos_list,
        'vendedores_list': vendedores_list,
        'sucursales_list': sucursales_list,
        'pedidos_detalle': pedidos_detalle_list,
        # Datos para Charts JSON
        'chart_dias_labels_json': json.dumps(chart_dias_labels),
        'chart_dias_ventas_json': json.dumps(chart_dias_ventas),
        'chart_dias_pedidos_json': json.dumps(chart_dias_pedidos),
        'chart_pagos_labels_json': json.dumps(chart_pagos_labels),
        'chart_pagos_data_json': json.dumps(chart_pagos_data),
        'chart_canales_labels_json': json.dumps(chart_canales_labels),
        'chart_canales_data_json': json.dumps(chart_canales_data),
        'chart_sucursales_labels_json': json.dumps(chart_sucursales_labels),
        'chart_sucursales_data_json': json.dumps(chart_sucursales_data),
    }


@login_required
def reportes_ventas(request):
    from preferencias.permissions import user_has_sales_permission, get_granular_sales_permissions, get_sales_ui_permissions
    if not (user_has_sales_permission(request, 'reportes', 'ver') or request.user.is_superuser):
        return render(request, 'error_sin_empresa.html', status=403)

    empresa_actual = get_empresa_actual(request)
    if not empresa_actual:
        return render(request, 'error_sin_empresa.html', status=403)

    datos = _calcular_datos_reporte_ventas(request, empresa_actual)
    
    from preferencias.models import Sucursal
    from django.contrib.auth.models import User
    
    sucursales = Sucursal.objects.filter(empresa=empresa_actual)
    vendedores_ids = Pedido.objects.filter(empresa=empresa_actual, vendedor__isnull=False).values_list('vendedor_id', flat=True).distinct()
    vendedores = User.objects.filter(id__in=vendedores_ids).order_by('first_name', 'username')
    if not vendedores.exists():
        vendedores = User.objects.filter(is_active=True).order_by('username')

    context = {
        'empresa_actual': empresa_actual,
        'datos': datos,
        'sucursales': sucursales,
        'vendedores': vendedores,
        'granular_sales_perms': get_granular_sales_permissions(request),
        'sales_ui_permissions': get_sales_ui_permissions(request),
    }
    return render(request, 'ventas/reportes.html', context)


@login_required
def exportar_reporte_ventas_excel(request):
    from preferencias.permissions import user_has_sales_permission
    if not (user_has_sales_permission(request, 'reportes', 'exportar') or request.user.is_superuser):
        return JsonResponse({'error': 'No tienes permisos para exportar reportes.'}, status=403)

    empresa_actual = get_empresa_actual(request)
    if not empresa_actual:
        return JsonResponse({'error': 'Empresa no encontrada.'}, status=403)

    datos = _calcular_datos_reporte_ventas(request, empresa_actual)

    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    from django.http import HttpResponse

    wb = openpyxl.Workbook()
    # Pestaña 1: Resumen Ejecutivo
    ws_resumen = wb.active
    ws_resumen.title = "Resumen Ejecutivo"

    # Estilos de formato
    teal_fill = PatternFill(start_color="00B8B9", end_color="00B8B9", fill_type="solid")
    dark_fill = PatternFill(start_color="1E293B", end_color="1E293B", fill_type="solid")
    font_header_white = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    font_title = Font(name="Calibri", size=15, bold=True, color="1E293B")
    font_bold = Font(name="Calibri", size=11, bold=True)
    font_sub = Font(name="Calibri", size=10, italic=True, color="64748B")
    border_thin = Border(
        left=Side(style='thin', color="CBD5E1"),
        right=Side(style='thin', color="CBD5E1"),
        top=Side(style='thin', color="CBD5E1"),
        bottom=Side(style='thin', color="CBD5E1")
    )

    # Título y Encabezado
    ws_resumen['A1'] = f"REPORTE GENERAL DE VENTAS - {empresa_actual.nombre.upper()}"
    ws_resumen['A1'].font = font_title
    ws_resumen['A2'] = f"Periodo: {datos['fecha_inicio_str']} al {datos['fecha_fin_str']} | Generado: {timezone.localtime().strftime('%Y-%m-%d %H:%M')}"
    ws_resumen['A2'].font = font_sub

    # Bloque 1: KPIs Clave
    ws_resumen['A4'] = "INDICADOR (KPI)"
    ws_resumen['B4'] = "VALOR"
    ws_resumen['A4'].fill = dark_fill
    ws_resumen['A4'].font = font_header_white
    ws_resumen['B4'].fill = dark_fill
    ws_resumen['B4'].font = font_header_white

    kpi_rows = [
        ("Ventas Totales Netas", float(datos['total_ventas']), "$#,##0.00"),
        ("Total de Pedidos / Tickets", datos['total_pedidos'], "#,##0"),
        ("Ticket Promedio", float(datos['ticket_promedio']), "$#,##0.00"),
        ("Subtotal Acumulado", float(datos['total_subtotal']), "$#,##0.00"),
        ("Descuentos Otorgados", float(datos['total_descuentos']), "$#,##0.00"),
        ("Impuestos (IVA)", float(datos['total_iva']), "$#,##0.00"),
        ("Costo Estimado de Mercancía", float(datos['total_costo']), "$#,##0.00"),
        ("Utilidad Bruta Estimada", float(datos['utilidad_bruta']), "$#,##0.00"),
        ("Margen Bruto Estimado", datos['margen_bruto_pct'] / 100.0, "0.00%"),
    ]

    for idx, (label, val, fmt) in enumerate(kpi_rows, start=5):
        c1 = ws_resumen.cell(row=idx, column=1, value=label)
        c2 = ws_resumen.cell(row=idx, column=2, value=val)
        c1.font = font_bold
        c1.border = border_thin
        c2.number_format = fmt
        c2.border = border_thin

    # Bloque 2: Métodos de Pago
    ws_resumen['D4'] = "MÉTODO DE PAGO"
    ws_resumen['E4'] = "MONTO COBRADO"
    ws_resumen['D4'].fill = teal_fill
    ws_resumen['D4'].font = font_header_white
    ws_resumen['E4'].fill = teal_fill
    ws_resumen['E4'].font = font_header_white

    fp_rows = [
        ("Efectivo", float(datos['ventas_por_forma_pago']['efectivo'])),
        ("Tarjeta (Débito/Crédito)", float(datos['ventas_por_forma_pago']['tarjeta'])),
        ("Transferencia", float(datos['ventas_por_forma_pago']['transferencia'])),
        ("Crédito a Clientes", float(datos['ventas_por_forma_pago']['credito'])),
        ("Otros", float(datos['ventas_por_forma_pago']['otros'])),
    ]
    for idx, (label, val) in enumerate(fp_rows, start=5):
        c1 = ws_resumen.cell(row=idx, column=4, value=label)
        c2 = ws_resumen.cell(row=idx, column=5, value=val)
        c1.border = border_thin
        c2.number_format = "$#,##0.00"
        c2.border = border_thin

    # Bloque 3: Crédito y Cobranza
    ws_resumen['D11'] = "CRÉDITO Y COBRANZA"
    ws_resumen['E11'] = "MONTO"
    ws_resumen['D11'].fill = dark_fill
    ws_resumen['D11'].font = font_header_white
    ws_resumen['E11'].fill = dark_fill
    ws_resumen['E11'].font = font_header_white

    cr_rows = [
        ("Créditos Otorgados en Periodo", float(datos['creditos_otorgados'])),
        ("Abonos Cobrados (Recuperación)", float(datos['creditos_recuperados'])),
        ("Saldo Pendiente de Cobro", float(datos['creditos_saldo_pendiente'])),
    ]
    for idx, (label, val) in enumerate(cr_rows, start=12):
        c1 = ws_resumen.cell(row=idx, column=4, value=label)
        c2 = ws_resumen.cell(row=idx, column=5, value=val)
        c1.border = border_thin
        c2.number_format = "$#,##0.00"
        c2.border = border_thin

    # Pestaña 2: Top Productos
    ws_prod = wb.create_sheet(title="Top Productos")
    headers_prod = ["Producto", "Clave / SKU", "Categoría", "Cant. Vendida", "Total Ventas ($)", "Costo Estimado ($)", "Utilidad ($)", "Margen (%)"]
    ws_prod.append(headers_prod)
    for col_num in range(1, len(headers_prod) + 1):
        cell = ws_prod.cell(row=1, column=col_num)
        cell.fill = teal_fill
        cell.font = font_header_white
        cell.alignment = Alignment(horizontal="center")

    for item in datos['top_productos']:
        ws_prod.append([
            item['nombre'],
            item['clave'],
            item['categoria'],
            item['cantidad'],
            float(item['total_venta']),
            float(item['costo_total']),
            float(item['utilidad']),
            item['margen_pct'] / 100.0
        ])
    for row in ws_prod.iter_rows(min_row=2, max_row=ws_prod.max_row):
        row[3].number_format = "#,##0"
        row[4].number_format = "$#,##0.00"
        row[5].number_format = "$#,##0.00"
        row[6].number_format = "$#,##0.00"
        row[7].number_format = "0.00%"
        for c in row:
            c.border = border_thin

    # Pestaña 3: Vendedores
    ws_vend = wb.create_sheet(title="Vendedores")
    headers_vend = ["Vendedor / Colaborador", "Tickets / Pedidos (#)", "Total Vendido ($)", "Ticket Promedio ($)", "Descuentos Otorgados ($)"]
    ws_vend.append(headers_vend)
    for col_num in range(1, len(headers_vend) + 1):
        cell = ws_vend.cell(row=1, column=col_num)
        cell.fill = dark_fill
        cell.font = font_header_white
        cell.alignment = Alignment(horizontal="center")

    for v in datos['vendedores_list']:
        ws_vend.append([
            v['nombre'],
            v['pedidos'],
            float(v['total']),
            float(v['ticket_promedio']),
            float(v['descuentos'])
        ])
    for row in ws_vend.iter_rows(min_row=2, max_row=ws_vend.max_row):
        row[1].number_format = "#,##0"
        row[2].number_format = "$#,##0.00"
        row[3].number_format = "$#,##0.00"
        row[4].number_format = "$#,##0.00"
        for c in row:
            c.border = border_thin

    # Pestaña 4: Detalle de Ventas
    ws_det = wb.create_sheet(title="Detalle de Ventas")
    headers_det = ["Folio", "Fecha", "Cliente", "Vendedor", "Sucursal", "Formas de Pago", "Subtotal ($)", "Descuento ($)", "IVA ($)", "Total ($)", "Canal", "Estado"]
    ws_det.append(headers_det)
    for col_num in range(1, len(headers_det) + 1):
        cell = ws_det.cell(row=1, column=col_num)
        cell.fill = teal_fill
        cell.font = font_header_white
        cell.alignment = Alignment(horizontal="center")

    for p in datos['pedidos_detalle']:
        ws_det.append([
            p['folio'],
            p['fecha_str'],
            p['cliente'],
            p['vendedor'],
            p['sucursal'],
            p['formas_pago'],
            float(p['subtotal']),
            float(p['descuento']),
            float(p['iva']),
            float(p['total']),
            p['canal'],
            p['estado_display']
        ])
    for row in ws_det.iter_rows(min_row=2, max_row=ws_det.max_row):
        row[6].number_format = "$#,##0.00"
        row[7].number_format = "$#,##0.00"
        row[8].number_format = "$#,##0.00"
        row[9].number_format = "$#,##0.00"
        for c in row:
            c.border = border_thin

    # Autoajuste de columnas
    for sheet in wb.worksheets:
        for col in sheet.columns:
            max_len = 0
            col_letter = col[0].column_letter
            for c in col:
                val = str(c.value or '')
                if len(val) > max_len:
                    max_len = len(val)
            sheet.column_dimensions[col_letter].width = max(max_len + 3, 12)

    response = HttpResponse(content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response['Content-Disposition'] = f'attachment; filename="Reporte_Ventas_{empresa_actual.nombre}_{datos["fecha_inicio_str"]}_{datos["fecha_fin_str"]}.xlsx"'
    wb.save(response)
    return response