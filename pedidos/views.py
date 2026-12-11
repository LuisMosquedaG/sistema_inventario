import os
import mimetypes
from django.shortcuts import render, redirect, get_object_or_404
from django.http import JsonResponse, HttpResponse, FileResponse, Http404
from .models import Pedido, DetallePedido, DocumentoPedido
from django.contrib import messages
from django.core.paginator import Paginator
from clientes.models import Cliente, ContactoCliente
from core.models import Producto, DetalleReceta
from cotizaciones.models import Cotizacion
from almacenes.models import Inventario, Almacen
from django.contrib.auth.decorators import login_required
from panel.models import Empresa
from django.utils import timezone
from decimal import Decimal
import json
import openpyxl
from django.db.models import F, Sum, Q, Count
from django.db import transaction
from collections import defaultdict
from solicitudcompras.models import SolicitudCompra, DetalleSolicitudCompra
from produccion.models import OrdenProduccion
from notificaciones.utils import crear_notificacion
from preferencias.permissions import require_sales_permission
from django.views.decorators.csrf import csrf_exempt

@login_required(login_url='/login/')
@require_sales_permission('pedidos', 'crear')
def descargar_plantilla_pedidos(request):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Plantilla Pedidos"
    
    # Encabezados: Referencia ayuda a agrupar productos en un mismo pedido
    headers = [
        'Referencia (Ej: PED-001)', 'Cliente (Nombre o ID)', 'Fecha (YYYY-MM-DD)', 
        'Producto (Nombre o ID)', 'Cantidad', 'Precio Unitario', 'Notas'
    ]
    
    ws.append(headers)
    
    # Ajustar ancho de columnas
    for col_idx, header in enumerate(headers, 1):
        ws.column_dimensions[openpyxl.utils.get_column_letter(col_idx)].width = len(header) + 5

    response = HttpResponse(content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response['Content-Disposition'] = 'attachment; filename="Plantilla_Pedidos.xlsx"'
    wb.save(response)
    return response

# --- HELPER MULTI-TENANCY ---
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
@require_sales_permission('pedidos', 'crear', json_response=True)
def importar_pedidos_ajax(request):
    if request.method == 'POST' and request.FILES.get('archivo_pedidos'):
        empresa_actual = get_empresa_actual(request)
        excel_file = request.FILES['archivo_pedidos']
        
        try:
            from datetime import datetime
            wb = openpyxl.load_workbook(excel_file)
            ws = wb.active
            rows = list(ws.iter_rows(values_only=True))
            
            if len(rows) < 2:
                return JsonResponse({'success': False, 'error': 'El archivo está vacío o no tiene datos.'})
            
            data_rows = rows[1:]
            
            # Agrupar por Referencia para crear un solo pedido con varias partidas
            pedidos_data = {}
            for idx, row in enumerate(data_rows, start=2):
                if not any(row): continue
                ref = str(row[0] or f"TEMP-{idx}").strip()
                if ref not in pedidos_data:
                    pedidos_data[ref] = {
                        'cliente_input': str(row[1] or '').strip(),
                        'fecha_raw': row[2],
                        'notas': str(row[6] or '').strip(),
                        'items': []
                    }
                pedidos_data[ref]['items'].append({
                    'prod_input': str(row[3] or '').strip(),
                    'cantidad': row[4] or 1,
                    'precio': row[5] or 0
                })

            creados = 0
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

                for ref, data in pedidos_data.items():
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

                        # Crear Pedido
                        pedido = Pedido.objects.create(
                            empresa=empresa_actual,
                            cliente=cliente,
                            vendedor=request.user,
                            sucursal=sucursal_obj,
                            estado='borrador',
                            notas=data['notas']
                        )

                        # Crear Detalles
                        for item in data['items']:
                            producto = None
                            if item['prod_input'].isdigit():
                                producto = Producto.objects.filter(id=int(item['prod_input']), empresa=empresa_actual).first()
                            if not producto:
                                producto = Producto.objects.filter(nombre__icontains=item['prod_input'], empresa=empresa_actual).first()
                            
                            if producto:
                                DetallePedido.objects.create(
                                    pedido=pedido,
                                    producto=producto,
                                    cantidad_solicitada=item['cantidad'],
                                    precio_unitario=item['precio'],
                                    estado_linea='pendiente'
                                )
                        
                        creados += 1
                    except Exception as e:
                        errores.append(f"Ref {ref}: {str(e)}")
            
            if creados == 0 and errores:
                return JsonResponse({'success': False, 'error': f"No se pudo importar nada. Errores: {', '.join(errores[:2])}"})

            msg = f'Importación exitosa. {creados} pedidos creados.'
            if errores: msg += f' ({len(errores)} errores)'
            return JsonResponse({'success': True, 'message': msg})

        except Exception as e:
            return JsonResponse({'success': False, 'error': f'Error al procesar: {str(e)}'})
            
    return JsonResponse({'success': False, 'error': 'Solicitud inválida.'})

@login_required(login_url='/login/')
@require_sales_permission('pedidos', 'ver')
def exportar_pedidos_excel(request):
    empresa_actual = get_empresa_actual(request)
    if not empresa_actual:
        return HttpResponse("No autorizado", status=403)

    # --- LÓGICA DE FILTRADO (Igual que dashboard_pedidos) ---
    q = request.GET.get('q', '')
    folio_pedido = request.GET.get('folio_pedido', '')
    folio_cotizacion = request.GET.get('folio_cotizacion', '')
    cliente_id = request.GET.get('cliente_id', '')
    contacto_id = request.GET.get('contacto_id', '')
    estado = request.GET.get('estado', '')
    sucursal_id_filtro = request.GET.get('sucursal', '')

    pedidos = Pedido.objects.filter(empresa=empresa_actual).select_related('cliente', 'vendedor', 'sucursal').order_by('-fecha_creacion')

    if q:
        pedidos = pedidos.filter(
            Q(id__icontains=q) | Q(cotizacion_origen_id__icontains=q) |
            Q(cliente__razon_social__icontains=q) | Q(cliente__nombre__icontains=q) |
            Q(cliente__apellidos__icontains=q) | Q(estado__icontains=q)
        )
    if folio_pedido:
        pedidos = pedidos.filter(id__icontains=folio_pedido)
    if folio_cotizacion:
        pedidos = pedidos.filter(cotizacion_origen_id__icontains=folio_cotizacion)
    if cliente_id and cliente_id != 'all':
        pedidos = pedidos.filter(cliente_id=cliente_id)
    if contacto_id and contacto_id != 'all':
        pedidos = pedidos.filter(contacto_id=contacto_id)
    if estado:
        pedidos = pedidos.filter(estado=estado)
    if sucursal_id_filtro:
        pedidos = pedidos.filter(sucursal_id=sucursal_id_filtro)

    # --- Generación del Excel ---
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Reporte de Pedidos"

    headers = [
        'ID', 'Cliente', 'Vendedor', 'Sucursal', 'Cotización Origen', 
        'Fecha Creación', 'Estado', 'Estado Envío', 'Total', 'Saldo Pendiente', 'Notas'
    ]
    ws.append(headers)

    for p in pedidos:
        cliente_str = p.cliente.razon_social if p.cliente.razon_social else f"{p.cliente.nombre} {p.cliente.apellidos}"
        ws.append([
            p.id, cliente_str, p.vendedor.get_full_name() or p.vendedor.username,
            p.sucursal.nombre if p.sucursal else "Principal",
            p.cotizacion_origen_id or "N/A",
            p.fecha_creacion.strftime('%Y-%m-%d %H:%M'),
            p.get_estado_display(),
            p.envio_status or "N/A",
            p.total_pedido,
            p.saldo_pendiente,
            p.notas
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
    response['Content-Disposition'] = f'attachment; filename="Reporte_Pedidos_{empresa_actual.nombre}.xlsx"'
    wb.save(response)
    return response

@login_required(login_url='/login/')
@transaction.atomic
@require_sales_permission('pedidos', 'crear', json_response=True)
def crear_pedido_manual(request):
    """Crea un pedido directamente desde el dashboard de pedidos"""
    empresa_actual = get_empresa_actual(request)
    if not empresa_actual:
        return JsonResponse({'success': False, 'error': 'Empresa no detectada'})

    if request.method == 'POST':
        try:
            cliente_id = request.POST.get('cliente')
            contacto_id = request.POST.get('contacto')
            notas = request.POST.get('notas', '')

            if not cliente_id:
                return JsonResponse({'success': False, 'error': 'El cliente es obligatorio.'})

            cliente = get_object_or_404(Cliente, id=cliente_id, empresa=empresa_actual)
            contacto = None
            if contacto_id:
                contacto = get_object_or_404(ContactoCliente, id=contacto_id, cliente=cliente)

            # Asignar sucursal desde la sesión
            sucursal_obj = None
            sucursal_id = request.session.get('sucursal_id')
            if sucursal_id:
                from preferencias.models import Sucursal
                try:
                    sucursal_obj = Sucursal.objects.get(id=sucursal_id, empresa=empresa_actual)
                except Sucursal.DoesNotExist:
                    pass

            # 1. Crear Cabecera
            fecha_str = request.POST.get('fecha')
            fecha_creacion = None
            if fecha_str:
                from django.utils.dateparse import parse_date
                from django.utils import timezone
                import datetime
                parsed_d = parse_date(fecha_str)
                if parsed_d:
                    if parsed_d == timezone.localdate():
                        fecha_creacion = timezone.now()
                    else:
                        current_time = timezone.localtime().time()
                        fecha_creacion = timezone.make_aware(
                            datetime.datetime.combine(parsed_d, current_time),
                            timezone.get_current_timezone()
                        )

            aplica_iva = request.POST.get('aplica_iva') == 'on'

            centro_costo_id = request.POST.get('centro_costo')
            centro_costo = None
            if centro_costo_id:
                from centros_costos.models import CentroCosto
                centro_costo = CentroCosto.objects.filter(id=centro_costo_id, empresa=empresa_actual, activo=True).first()

            moneda_id = request.POST.get('moneda') or request.POST.get('moneda_id')
            moneda_obj = None
            if moneda_id:
                from preferencias.models import Moneda
                moneda_obj = Moneda.objects.filter(id=moneda_id, empresa=empresa_actual).first()

            tipo_cambio_raw = request.POST.get('tipo_cambio', '1.0000')
            try:
                tipo_cambio_val = Decimal(str(tipo_cambio_raw or '1.0000'))
            except Exception:
                tipo_cambio_val = Decimal('1.0000')

            create_kwargs = {
                'cliente': cliente,
                'contacto': contacto,
                'vendedor': request.user,
                'empresa': empresa_actual,
                'sucursal': sucursal_obj,
                'centro_costo': centro_costo,
                'moneda': moneda_obj,
                'tipo_cambio': tipo_cambio_val,
                'estado': 'borrador',
                'notas': notas,
                'aplica_iva': aplica_iva
            }
            if fecha_creacion:
                create_kwargs['fecha_creacion'] = fecha_creacion

            nuevo_pedido = Pedido.objects.create(**create_kwargs)

            # 2. Guardar Detalles
            productos_ids = request.POST.getlist('producto_id[]')
            cantidades = request.POST.getlist('cantidad[]')
            precios = request.POST.getlist('precio_unitario[]')

            count = 0
            for prod_id, cant, prec in zip(productos_ids, cantidades, precios):
                if prod_id and prod_id != '':
                    producto_obj = get_object_or_404(Producto, id=prod_id, empresa=empresa_actual)
                    DetallePedido.objects.create(
                        pedido=nuevo_pedido,
                        producto=producto_obj,
                        cantidad_solicitada=Decimal(str(cant)),
                        precio_unitario=Decimal(str(prec)),
                        estado_linea='pendiente'
                    )
                    count += 1
            
            if count == 0:
                # Si no hay productos, cancelamos la transacción (por el atomic)
                raise Exception("Debes agregar al menos un producto al pedido.")

            crear_notificacion(
                empresa=empresa_actual,
                actor=request.user,
                mensaje=f'creó el pedido manual #{nuevo_pedido.id:04d}',
                propietario=request.user
            )
            return JsonResponse({'success': True})

        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)})

    return JsonResponse({'success': False, 'error': 'Método no permitido'})

from django.db.models import Q

@login_required(login_url='/login/')
@require_sales_permission('pedidos', 'ver')
def dashboard_pedidos(request):
    list(messages.get_messages(request))
    empresa_actual = get_empresa_actual(request)
    if not empresa_actual:
        return render(request, 'error_sin_empresa.html', status=403)

    # --- LÓGICA DE FILTRADO ---
    q = request.GET.get('q', '')
    folio_pedido = request.GET.get('folio_pedido', '')
    folio_cotizacion = request.GET.get('folio_cotizacion', '')
    cliente_id = request.GET.get('cliente_id', '')
    contacto_id = request.GET.get('contacto_id', '')
    fecha = request.GET.get('fecha', '')
    estado = request.GET.get('estado', '')
    sucursal_id_filtro = request.GET.get('sucursal', '')

    lista_pedidos = Pedido.objects.filter(empresa=empresa_actual).select_related('cliente', 'vendedor', 'sucursal', 'sesion_caja').annotate(
        num_documentos=Count('documentos', distinct=True)
    ).order_by('-fecha_creacion')

    if q:
        lista_pedidos = lista_pedidos.filter(
            Q(id__icontains=q) |
            Q(cotizacion_origen_id__icontains=q) |
            Q(cliente__razon_social__icontains=q) |
            Q(cliente__nombre__icontains=q) |
            Q(cliente__apellidos__icontains=q) |
            Q(estado__icontains=q)
        )
    if folio_pedido:
        lista_pedidos = lista_pedidos.filter(id__icontains=folio_pedido)
    if folio_cotizacion:
        lista_pedidos = lista_pedidos.filter(cotizacion_origen_id__icontains=folio_cotizacion)
    if cliente_id and cliente_id != 'all':
        lista_pedidos = lista_pedidos.filter(cliente_id=cliente_id)
    if contacto_id and contacto_id != 'all':
        lista_pedidos = lista_pedidos.filter(contacto_id=contacto_id)
    if fecha:
        try:
            lista_pedidos = lista_pedidos.filter(fecha_creacion__date=fecha)
        except:
            pass
    if estado:
        lista_pedidos = lista_pedidos.filter(estado=estado)
    if sucursal_id_filtro:
        lista_pedidos = lista_pedidos.filter(sucursal_id=sucursal_id_filtro)

    # Para el buscador visual y cascada
    cliente_nombre_display = ""
    contactos_del_cliente = []
    contacto_nombre_display = ""

    if cliente_id and cliente_id != 'all':
        try:
            c_obj = Cliente.objects.get(id=cliente_id, empresa=empresa_actual)
            cliente_nombre_display = c_obj.razon_social if c_obj.razon_social else f"{c_obj.nombre} {c_obj.apellidos}"
            
            # Cargar contactos para la cascada
            contactos_del_cliente = ContactoCliente.objects.filter(cliente=c_obj)
            
            if contacto_id and contacto_id != 'all':
                cont_obj = contactos_del_cliente.get(id=contacto_id)
                contacto_nombre_display = cont_obj.nombre_completo
        except:
            pass

    filtros = {
        'q': q,
        'folio_pedido': folio_pedido,
        'folio_cotizacion': folio_cotizacion,
        'cliente_id': cliente_id,
        'cliente_nombre': cliente_nombre_display,
        'contacto_id': contacto_id,
        'contacto_nombre': contacto_nombre_display,
        'fecha': fecha,
        'estado': estado,
        'sucursal': sucursal_id_filtro
    }
    
    # PAGINACIÓN
    paginator = Paginator(lista_pedidos, 20)
    page_number = request.GET.get('page')
    page_obj = paginator.get_page(page_number)

    # --- FIN LÓGICA DE FILTRADO ---
    from preferencias.models import Sucursal
    sucursales = Sucursal.objects.filter(empresa=empresa_actual).order_by('nombre')

    # --- DATOS PARA EL MODAL DE NUEVO PEDIDO ---
    clientes = Cliente.objects.filter(empresa=empresa_actual)
    productos = Producto.objects.filter(empresa=empresa_actual)

    # --- DATOS PARA EL MODAL DE PAGO ---
    from tesoreria.models import CajaBanco
    from preferencias.models import Moneda
    from categorias.models import ListaPrecioCosto
    
    cajas = CajaBanco.objects.filter(empresa=empresa_actual, activo=True)
    monedas = Moneda.objects.filter(empresa=empresa_actual)
    listas_precios = ListaPrecioCosto.objects.filter(empresa=empresa_actual, tipo='precio', activo=True).order_by('nombre')

    from centros_costos.models import CentroCosto
    centros_costos = CentroCosto.para_usuario(empresa_actual, request.user)

    contexto = {
        'page_obj': page_obj,
        'clientes': clientes,
        'productos': productos,
        'listas_precios': listas_precios,
        'cajas': cajas,
        'monedas': monedas,
        'sucursales': sucursales,
        'centros_costos': centros_costos,
        'contactos_filtro': contactos_del_cliente,
        'filtros': filtros,
        'hoy': timezone.now().date()
    }
    return render(request, 'dashboard_pedidos.html', contexto)

@login_required(login_url='/login/')
@require_sales_permission('pedidos', 'crear')
def crear_pedido_desde_cotizacion(request, cotizacion_id):
    """Convierte una Cotización Aprobada en un Pedido en estado Borrador"""
    empresa_actual = get_empresa_actual(request)
    if not empresa_actual:
        messages.error(request, "No tienes empresa asignada.")
        return redirect('dashboard_cotizaciones')

    try:
        # 1. Obtener cotización
        cotizacion = get_object_or_404(Cotizacion, id=cotizacion_id, empresa=empresa_actual)
        
        if cotizacion.estado != 'aprobada':
            messages.error(request, 'Solo se pueden crear pedidos desde cotizaciones Aprobadas.')
            return redirect('dashboard_cotizaciones')

        # Asignar sucursal desde la sesión
        sucursal_obj = None
        sucursal_id = request.session.get('sucursal_id')
        if sucursal_id:
            from preferencias.models import Sucursal
            try:
                sucursal_obj = Sucursal.objects.get(id=sucursal_id, empresa=empresa_actual)
            except Sucursal.DoesNotExist:
                pass

        # 2. Crear Pedido (Cabecera)
        nuevo_pedido = Pedido.objects.create(
            cliente=cotizacion.cliente,
            contacto=cotizacion.contacto,
            vendedor=request.user,
            empresa=empresa_actual,
            sucursal=sucursal_obj,
            centro_costo=getattr(cotizacion, 'centro_costo', None),
            cotizacion_origen_id=cotizacion.id,
            estado='borrador', # Inicia en borrador para que el usuario revise antes de confirmar
            aplica_iva=cotizacion.aplica_iva
        )

        # 3. Migrar Detalles
        for det_cot in cotizacion.detalles.all():
            DetallePedido.objects.create(
                pedido=nuevo_pedido,
                producto=det_cot.producto,
                cantidad_solicitada=det_cot.cantidad,
                precio_unitario=det_cot.precio_unitario,
                estado_linea='pendiente' # Inicialmente pendiente de validación
            )

        # 4. Actualizar estado de la Cotización
        cotizacion.estado = 'ganada'
        cotizacion.resultado = 'ganada'
        cotizacion.save()

        crear_notificacion(
            empresa=empresa_actual,
            actor=request.user,
            mensaje=f'generó el pedido #{nuevo_pedido.id:04d} desde {cotizacion.folio_completo}',
            propietario=request.user
        )
        return redirect('dashboard_pedidos')

    except Exception as e:
        messages.error(request, f'Error al crear pedido: {str(e)}')
        return redirect('dashboard_cotizaciones')

@login_required(login_url='/login/')
@require_sales_permission('pedidos', 'validar_stock')
def validar_pedido(request, pedido_id):
    """
    Diagnóstico básico. Deja la lógica de decisión de compra/producción
    para cuando el usuario da clic en "Solicitar".
    """
    empresa_actual = get_empresa_actual(request)
    pedido = get_object_or_404(Pedido, id=pedido_id, empresa=empresa_actual)

    if pedido.estado not in ['borrador', 'revision']:
        messages.warning(request, 'Este pedido ya ha sido procesado.')
        return redirect('dashboard_pedidos')

    # Si ya estaba en revisión, deshacemos divisiones y divisiones previas para re-evaluar de cero
    if pedido.estado == 'revision':
        hijos = [d for d in pedido.detalles.all() if d.parent_line is not None]
        for hijo in hijos:
            parent = hijo.parent_line
            if parent:
                parent.cantidad_solicitada += hijo.cantidad_solicitada
                parent.estado_linea = 'pendiente'
                parent.save()
            hijo.delete()

        for detalle in pedido.detalles.all():
            detalle.estado_linea = 'pendiente'
            detalle.save()

    # 1. Diagnosticar líneas
    for detalle in pedido.detalles.all():
        
        # --- NUEVO: Omitir validación de stock para servicios ---
        if detalle.producto.tipo == 'servicio':
            detalle.estado_linea = 'pendiente'
            detalle.save()
            continue
        # --------------------------------------------------------

        stock_libre = detalle.producto.stock_disponible
        solicitado = detalle.cantidad_solicitada
        
        # --- LÓGICA PARA PRODUCCIÓN ---
        if detalle.producto.tipo_abastecimiento == 'produccion':
            if detalle.producto.es_descuento_directo_receta:
                # Switch "Producción" apagado: se valida disponibilidad directa de insumos de su receta
                stock_directo = max(stock_libre, detalle.producto.stock_disponible_por_receta)
                if stock_directo >= solicitado:
                    detalle.estado_linea = 'pendiente'
                    detalle.save()
                else:
                    detalle.estado_linea = 'compra'
                    detalle.save()
            else:
                if stock_libre >= solicitado:
                    # Hay producto terminado, se puede reservar directo
                    detalle.estado_linea = 'pendiente'
                    detalle.save()
                else:
                    # No hay producto terminado. Lo marcamos como COMPRA.
                    # El botón "Solicitar" se encargará de pedir los componentes.
                    detalle.estado_linea = 'compra'
                    detalle.save()

        # --- LÓGICA NORMAL (STOCK / COMPRA) ---
        elif detalle.producto.tipo_abastecimiento in ['stock', 'compra']:
            
            if stock_libre >= solicitado:
                detalle.estado_linea = 'pendiente'
                detalle.save()
                
            elif stock_libre > 0:
                # Stock Parcial
                faltante = solicitado - stock_libre
                
                DetallePedido.objects.create(
                    pedido=detalle.pedido,
                    producto=detalle.producto,
                    cantidad_solicitada=faltante,
                    precio_unitario=detalle.precio_unitario,
                    estado_linea='compra',
                    parent_line=detalle
                )
                
                detalle.cantidad_solicitada = stock_libre
                detalle.estado_linea = 'pendiente'
                detalle.save()
                
            else:
                # Sin Stock
                detalle.estado_linea = 'compra'
                detalle.save()

    pedido.estado = 'revision'
    pedido.save()
    
    return redirect('dashboard_pedidos')

@login_required(login_url='/login/')
@require_sales_permission('pedidos', 'revision', json_response=True)
def api_detalle_pedido(request, pedido_id):
    empresa_actual = get_empresa_actual(request)
    pedido = get_object_or_404(Pedido, id=pedido_id, empresa=empresa_actual)
    
    # 1. OBTENER TODOS LOS DETALLES
    # Obtenemos todo, el orden por ID no importa ahora, lo reordenaremos abajo
    todos_los_detalles = pedido.detalles.all()
    
    # 2. REORDENAMIENTO LÓGICO (ALGORITMO DE JERARQUÍA)
    # Separamos en Raíces (sin padre) e Hijos (con padre)
    raices = []
    mapa_hijos = defaultdict(list)
    
    for det in todos_los_detalles:
        if det.parent_line:
            # Guardamos al hijo en la lista de su padre
            mapa_hijos[det.parent_line.id].append(det)
        else:
            # Es una línea principal
            raices.append(det)
            
    # Función auxiliar para construir la lista final ordenada
    lista_ordenada_final = []
    
    def agregar_con_hijos(detalle):
        lista_ordenada_final.append(detalle)
        # Si este detalle tiene hijos, los agregamos inmediatamente después (recursivo)
        hijos = mapa_hijos.get(detalle.id, [])
        # Ordenamos hijos por ID por si hay varios, para que salgan en orden
        hijos.sort(key=lambda x: x.id) 
        for hijo in hijos:
            agregar_con_hijos(hijo)
            
    # Construimos la lista final recorriendo las raíces
    for raiz in raices:
        agregar_con_hijos(raiz)
        
    # 3. ASIGNAR NÚMEROS DE PARTIDA BASADOS EN EL ORDEN VISUAL
    # Ahora que la lista está ordenada (Padre -> Hijo -> Padre -> Hijo...)
    # El número de partida será secuencial 1, 2, 3... según lo que ve el usuario.
    mapa_partidas = {det.id: (i + 1) for i, det in enumerate(lista_ordenada_final)}
    
    # 4. GENERAR LA RESPUESTA JSON
    detalles_data = []
    for det in lista_ordenada_final:
        stock_total = det.producto.stock_total
        stock_disponible = det.producto.stock_disponible
        stock_reservado = stock_total - stock_disponible
        if det.producto.es_descuento_directo_receta and stock_disponible < det.cantidad_solicitada:
            stock_receta = det.producto.stock_disponible_por_receta
            if stock_receta > stock_disponible:
                stock_disponible = stock_receta
                stock_total = max(stock_total, stock_receta)
        
        # Lógica de etiqueta de parte de...
        texto_parte_de = ""
        if det.parent_line_id:
            num_partida_padre = mapa_partidas.get(det.parent_line_id, "?")
            texto_parte_de = f"(Parte de Partida {num_partida_padre})"
        
        detalles_data.append({
            'id': det.id,
            'producto': det.producto.nombre,
            'solicitado': det.cantidad_solicitada,
            'stock_total': stock_total,
            'stock_reservado': stock_reservado,
            'stock_disponible': stock_disponible,
            'estado_linea': det.estado_linea,
            'estado_display': det.get_estado_linea_display(),
            'texto_parte_de': texto_parte_de
        })
        
    return JsonResponse({'detalles': detalles_data})

@login_required(login_url='/login/')
@require_sales_permission('pedidos', 'revision')
def completar_linea_pedido(request, detalle_id):
    """
    Acción manual para marcar que un producto de "Compra" o "Producción" ya llegó/terminó.
    Esto mueve la línea a 'completo'.
    """
    empresa_actual = get_empresa_actual(request)
    # Necesitamos buscar el detalle a través del pedido para validar empresa
    detalle = get_object_or_404(DetallePedido, id=detalle_id)
    pedido = get_object_or_404(Pedido, id=detalle.pedido.id, empresa=empresa_actual)

    if detalle.estado_linea in ['compra', 'produccion', 'parcial']:
        detalle.estado_linea = 'completo'
        detalle.cantidad_entregada = detalle.cantidad_solicitada
        detalle.save()
        
        # Verificar si todo el pedido está completo
        verificar_completitud_pedido(pedido)

    return redirect('dashboard_pedidos')

def verificar_completitud_pedido(pedido):
    """Revisa si todas las líneas están completas para generar la venta"""
    detalles = pedido.detalles.all()
    if all(d.estado_linea == 'completo' for d in detalles):
        pedido.estado = 'completo'
        pedido.save()
        
        # --- GENERAR VENTA AQUÍ ---
        # Intenta importar el modelo Venta. Ajusta la ruta según tu estructura real.
        try:
            from ventas.models import Venta # Ajustar ruta si es necesario
            for det in detalles:
                Venta.objects.create(
                    producto=det.producto,
                    cliente=str(pedido.cliente),
                    cantidad=det.cantidad_solicitada,
                    total=det.subtotal,
                    fecha=timezone.now(),
                    empresa=pedido.empresa
                )
            # Nota: Aquí podrías guardar un mensaje en sesión, pero como es función auxiliar interna,
            # lo ideal es que la vista que llama maneje el mensaje de éxito de venta.
        except ImportError:
            pass # Si no existe el modelo ventas, no falla el proceso de pedido

@login_required(login_url='/login/')
@transaction.atomic # Asegura que si falla, no guarde nada a medias
@require_sales_permission('pedidos', 'reservar', json_response=True)
def ejecutar_reserva(request, detalle_id):
    """
    Reserva físicamente el stock en Inventario y marca la línea como 'reservado'
    """
    from almacenes.models import Inventario
    from django.db.models import F

    empresa_actual = get_empresa_actual(request)
    
    # Obtener el detalle
    detalle = get_object_or_404(DetallePedido, id=detalle_id)
    
    # Seguridad: Verificar que el detalle pertenezca a un pedido de la empresa
    pedido = get_object_or_404(Pedido, id=detalle.pedido.id, empresa=empresa_actual)

    if detalle.estado_linea != 'pendiente':
        return JsonResponse({'success': False, 'error': 'Esta línea ya fue procesada o no se puede reservar.'})

    # --- NUEVO: Omitir reserva física para servicios ---
    if detalle.producto.tipo == 'servicio':
        detalle.estado_linea = 'reservado'
        detalle.save()
        
        # Verificar si el pedido está COMPLETO
        lineas_pendientes = pedido.detalles.filter(
            estado_linea__in=['pendiente', 'compra', 'en_proceso', 'produccion', 'comprado']
        ).count()

        if lineas_pendientes == 0:
            pedido.estado = 'completo'
            pedido.save()

        return JsonResponse({'success': True, 'message': 'Servicio marcado como listo.'})
    # ----------------------------------------------------

    # 1. Verificar que todavía haya stock libre (por si acaso alguien más compró mientras tanto)
    stock_libre = detalle.producto.stock_disponible

    # --- DESCUENTO DIRECTO POR RECETA (Switch "Producción" apagado) ---
    if detalle.producto.es_descuento_directo_receta and stock_libre < detalle.cantidad_solicitada:
        receta_items = list(DetalleReceta.objects.filter(producto_padre=detalle.producto).select_related('componente'))
        # Validar disponibilidad de todos los componentes de la receta
        for item_r in receta_items:
            comp = item_r.componente
            if comp.tipo == 'servicio':
                continue
            cant_comp_req = Decimal(str(item_r.cantidad or 0)) * Decimal(str(detalle.cantidad_solicitada))
            if comp.stock_disponible < cant_comp_req:
                detalle.estado_linea = 'compra'
                detalle.save()
                return JsonResponse({
                    'success': False,
                    'error': f'Stock insuficiente del insumo "{comp.nombre}" (receta de {detalle.producto.nombre}). Disponible: {comp.stock_disponible}, Requerido: {cant_comp_req}.',
                    'reverted': True
                })

        # Reservar físicamente cada componente de la receta en Inventario
        for item_r in receta_items:
            comp = item_r.componente
            if comp.tipo == 'servicio':
                continue
            faltante_comp = Decimal(str(item_r.cantidad or 0)) * Decimal(str(detalle.cantidad_solicitada))
            invs_comp = Inventario.objects.filter(
                producto=comp,
                almacen__empresa=empresa_actual
            ).annotate(
                disponible_calc=F('cantidad') - F('reservado')
            ).order_by('-disponible_calc')

            for inv_c in invs_comp:
                if faltante_comp <= 0:
                    break
                disp_c = Decimal(str(inv_c.disponible_calc))
                if disp_c > 0:
                    tomar = min(disp_c, faltante_comp)
                    inv_c.reservado = Decimal(str(inv_c.reservado)) + tomar
                    inv_c.save(update_fields=['reservado'])
                    faltante_comp -= tomar

        detalle.estado_linea = 'reservado'
        detalle.save()

        crear_notificacion(
            empresa=empresa_actual,
            actor=request.user,
            mensaje=f'reservó insumos de receta para {detalle.cantidad_solicitada} pz de {detalle.producto.nombre} en Pedido #{pedido.id:04d}',
            propietario=pedido.vendedor
        )

        lineas_pendientes = pedido.detalles.filter(
            estado_linea__in=['pendiente', 'compra', 'en_proceso', 'produccion', 'comprado']
        ).count()
        if lineas_pendientes == 0:
            pedido.estado = 'completo'
            pedido.save()

        return JsonResponse({'success': True, 'message': 'Insumos de receta reservados correctamente.'})

    if stock_libre < detalle.cantidad_solicitada:
        # SI YA NO HAY STOCK: Regresamos el estado a 'compra' para que el usuario pueda solicitarlo
        detalle.estado_linea = 'compra'
        detalle.save()
        return JsonResponse({
            'success': False, 
            'error': 'Ya no hay stock suficiente para reservar. La partida ha sido marcada como falta de stock.',
            'reverted': True
        })

    # 2. Realizar la Reserva Física
    faltante_por_reservar = detalle.cantidad_solicitada
    
    inventarios_con_stock = Inventario.objects.filter(
        producto=detalle.producto
    ).annotate(
        disponible_calc=F('cantidad') - F('reservado')
    ).order_by('-disponible_calc')

    for inv in inventarios_con_stock:
        if faltante_por_reservar <= 0:
            break
        
        cuanto_puedo_reservar_aqui = inv.disponible_calc
        
        if cuanto_puedo_reservar_aqui > 0:
            if cuanto_puedo_reservar_aqui >= faltante_por_reservar:
                inv.reservado += faltante_por_reservar
                inv.save()
                faltante_por_reservar = 0
            else:
                inv.reservado += cuanto_puedo_reservar_aqui
                inv.save()
                faltante_por_reservar -= cuanto_puedo_reservar_aqui

    # 3. Actualizar estado de la línea
    detalle.estado_linea = 'reservado'
    detalle.save()

    crear_notificacion(
        empresa=empresa_actual,
        actor=request.user,
        mensaje=f'reservó {detalle.cantidad_solicitada} pz de {detalle.producto.nombre} para Pedido #{pedido.id:04d}',
        propietario=pedido.vendedor
    )

    # --- NUEVA LÓGICA: Verificar si el pedido está COMPLETO ---
    # Buscamos si quedan líneas que NO estén 'reservadas' o 'completas'
    # (es decir, si quedan pendientes, en compra o en proceso)
    lineas_pendientes = pedido.detalles.filter(
        estado_linea__in=['pendiente', 'compra', 'en_proceso', 'produccion', 'comprado']
    ).count()

    # Si el contador es 0, significa que todo el pedido está listo (reservado)
    if lineas_pendientes == 0:
        pedido.estado = 'completo'
        pedido.save()

    return JsonResponse({'success': True, 'message': 'Stock reservado correctamente.'})

@login_required(login_url='/login/')
@require_sales_permission('pedidos', 'generar_solicitud_global')
def generar_solicitud_global(request, pedido_id):
    """
    Genera UNA sola solicitud de compra para TODAS las partidas 'compra' del pedido.
    Explosiona recetas de producción y agrupa componentes.
    """
    empresa_actual = get_empresa_actual(request)
    pedido = get_object_or_404(Pedido, id=pedido_id, empresa=empresa_actual)

    # 1. Buscar todas las líneas que necesitan compra
    lineas_a_comprar = DetallePedido.objects.filter(pedido=pedido, estado_linea='compra')

    # --- NUEVO: Validar si se requiere pago previo para solicitar ---
    from preferencias.permissions import user_has_sales_permission
    if user_has_sales_permission(request, 'pedidos', 'PagarParaPedido'):
        if pedido.pago_estado != 'pagado':
            error_msg = f'El pedido #{pedido.id} debe estar pagado para generar una solicitud de compra.'
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return JsonResponse({'success': False, 'error': error_msg})
            messages.error(request, error_msg)
            return redirect('dashboard_pedidos')
    # ----------------------------------------------------------------

    if not lineas_a_comprar.exists():
        error_msg = 'No hay partidas pendientes de compra en este pedido.'
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'error': error_msg})
        messages.warning(request, error_msg)
        return redirect('dashboard_pedidos')

    # 2. Buscar o Crear la Solicitud de Compra Maestra para este pedido
    solicitud_maestra = SolicitudCompra.objects.filter(
        pedido_origen=pedido,
        estado='borrador',
        empresa=empresa_actual
    ).first()

    if not solicitud_maestra:
        solicitud_maestra = SolicitudCompra.objects.create(
            pedido_origen=pedido,
            solicitante=request.user,
            empresa=empresa_actual,
            estado='borrador',
            sucursal=pedido.sucursal,
            notas="Solicitud Global Generada Automáticamente"
        )

    # 3. Mapa para agrupar items en la solicitud (evita duplicados)
    mapa_solicitud = {}
    
    # Precargar items que ya estén en la solicitud
    for det_sol in solicitud_maestra.detalles.all():
        mapa_solicitud[det_sol.producto.id] = det_sol

    # Buscar Almacén y Moneda por defecto
    almacen_def = Almacen.objects.filter(empresa=empresa_actual, sucursal=pedido.sucursal).first()
    if not almacen_def:
        almacen_def = Almacen.objects.filter(empresa=empresa_actual).first()
    
    from preferencias.models import Moneda
    moneda_def = Moneda.objects.filter(empresa=empresa_actual, siglas='MXN').first()
    if not moneda_def:
        moneda_def = Moneda.objects.filter(empresa=empresa_actual).first()

    lineas_procesadas_ids = []

    # 4. Procesar cada línea del pedido
    for linea_pedido in lineas_a_comprar:
        producto = linea_pedido.producto
        linea_ok = False
        
        # --- CASO A: PRODUCCIÓN ---
        if producto.tipo_abastecimiento == 'produccion':
            if not almacen_def:
                messages.error(request, f'No se pudo procesar "{producto.nombre}" porque no hay almacenes registrados.')
                continue

            receta = DetalleReceta.objects.filter(producto_padre=producto)
            if not receta.exists():
                messages.error(request, f'El producto "{producto.nombre}" es de producción pero NO TIENE RECETA asignada.')
                continue

            # Solo crear Orden de Producción si el switch "Producción" está encendido
            op = None
            if producto.requiere_produccion:
                op = OrdenProduccion.objects.create(
                    empresa=empresa_actual,
                    producto=producto,
                    cantidad=linea_pedido.cantidad_solicitada,
                    pedido_origen=pedido,
                    solicitante=request.user,
                    almacen=almacen_def,
                    estado='borrador',
                    notas=f"Generada automáticamente desde Pedido #{pedido.id}",
                    sucursal=pedido.sucursal
                )

            componentes_agregados = False
            for item_receta in receta:
                if op is not None:
                    from produccion.models import DetalleOrdenProduccion
                    DetalleOrdenProduccion.objects.create(
                        orden_produccion=op,
                        producto=item_receta.componente,
                        cantidad=item_receta.cantidad * linea_pedido.cantidad_solicitada
                    )

                componente = item_receta.componente
                cantidad_necesaria = item_receta.cantidad * linea_pedido.cantidad_solicitada
                stock_componente = componente.stock_disponible
                
                if stock_componente < cantidad_necesaria:
                    faltante = cantidad_necesaria - stock_componente
                    
                    if componente.id in mapa_solicitud:
                        det_sol_existente = mapa_solicitud[componente.id]
                        det_sol_existente.cantidad_solicitada += faltante
                        if not det_sol_existente.detalle_pedido_origen:
                            det_sol_existente.detalle_pedido_origen = linea_pedido
                        det_sol_existente.save()
                    else:
                        nuevo_det = DetalleSolicitudCompra.objects.create(
                            solicitud=solicitud_maestra,
                            producto=componente,
                            cantidad_solicitada=faltante,
                            costo_unitario=componente.precio_costo,
                            almacen=almacen_def,
                            moneda=moneda_def,
                            detalle_pedido_origen=linea_pedido
                        )
                        mapa_solicitud[componente.id] = nuevo_det
                    componentes_agregados = True
            
            if not componentes_agregados:
                messages.warning(request, f'El producto "{producto.nombre}" se ignora porque YA TIENES STOCK SUFICIENTE de todos sus componentes.')
            
            linea_ok = True

        # --- CASO B: STOCK / COMPRA (NORMAL) ---
        else:
            if producto.id in mapa_solicitud:
                det_sol_existente = mapa_solicitud[producto.id]
                det_sol_existente.cantidad_solicitada += linea_pedido.cantidad_solicitada
                det_sol_existente.costo_unitario = producto.precio_costo
                if not det_sol_existente.detalle_pedido_origen:
                    det_sol_existente.detalle_pedido_origen = linea_pedido
                det_sol_existente.save()
            else:
                nuevo_det = DetalleSolicitudCompra.objects.create(
                    solicitud=solicitud_maestra,
                    producto=producto,
                    cantidad_solicitada=linea_pedido.cantidad_solicitada,
                    costo_unitario=producto.precio_costo,
                    almacen=almacen_def,
                    moneda=moneda_def,
                    detalle_pedido_origen=linea_pedido
                )
                mapa_solicitud[producto.id] = nuevo_det
            linea_ok = True

        if linea_ok:
            lineas_procesadas_ids.append(linea_pedido.id)

    # 5. Actualizar el estado de solo las líneas procesadas
    DetallePedido.objects.filter(id__in=lineas_procesadas_ids).update(estado_linea='en_proceso')

    # NOTIFICACIÓN
    crear_notificacion(
        empresa=empresa_actual,
        mensaje=f"Se ha generado una Solicitud de Compra Global desde el Pedido #{pedido.id}",
        actor=request.user,
        propietario=pedido.vendedor if pedido.vendedor else None
    )

    msg = f'Solicitud Global generada exitosamente con {len(mapa_solicitud)} ítems únicos.'
    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        return JsonResponse({'success': True, 'message': msg})
    
    return redirect('dashboard_solicitudcompras')

@login_required(login_url='/login/')
@require_sales_permission('pedidos', 'ver', json_response=True)
def obtener_pedido_json(request, pedido_id):
    """Devuelve los datos de un pedido específico para visualizar"""
    try:
        empresa_actual = get_empresa_actual(request)
        pedido = get_object_or_404(Pedido, id=pedido_id, empresa=empresa_actual)
        
        fecha_recoleccion = ''
        if pedido.notas:
            m_rec = re.search(r'Fecha de Recolección:\s*([^\n\r]+)', pedido.notas)
            if m_rec:
                fecha_recoleccion = m_rec.group(1).strip()

        data = {
            'folio': f"PED-{pedido.id:04d}",
            'cliente_nombre': pedido.cliente.razon_social or f"{pedido.cliente.nombre} {pedido.cliente.apellidos}",
            'cliente_tel': pedido.cliente.telefono or '--',
            'cliente_email': pedido.cliente.email or '--',
            'contacto_nombre': pedido.contacto.nombre_completo if pedido.contacto else 'Sin contacto',
            'contacto_tel': pedido.contacto.telefono_1 if pedido.contacto else '--',
            'contacto_email': pedido.contacto.correo_1 if pedido.contacto else '--',
            'fecha': pedido.fecha_creacion.strftime('%d/%m/%Y'),
            'fecha_recoleccion': fecha_recoleccion or '--',
            'sucursal': pedido.sucursal.nombre if pedido.sucursal else '--',
            'cotizacion_folio': f"COT-{pedido.cotizacion_origen_id:04d}" if pedido.cotizacion_origen_id else '--',
            'notas': (pedido.notas or '').strip(),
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
                'descripcion': (det.producto.descripcion or '').strip(),
                'unidad_medida': u_med,
                'solicitado': det.cantidad_solicitada,
                'precio': str(det.precio_unitario),
                'subtotal': str(det.subtotal),
                'iva_monto': str(det.iva_monto),
                'total': str(det.total),
                'estado': det.get_estado_linea_display()
            })

        data['subtotal_total'] = str(pedido.calcular_subtotal)
        data['iva_total'] = str(pedido.calcular_iva)
        data['gran_total'] = str(pedido.calcular_total)
        data['moneda'] = pedido.moneda.siglas if pedido.moneda else 'MXN'
        data['tipo_cambio'] = float(pedido.tipo_cambio or 1.0)
        data['total_en_pesos'] = float(pedido.total_en_pesos)

        return JsonResponse(data)
    except Exception as e:
        return JsonResponse({'error': str(e)}, status=500)

@login_required(login_url='/login/')
@require_sales_permission('pedidos', 'imprimir')
def imprimir_pedido(request, pk):
    """Genera la vista para impresión de pedido (PDF)"""
    empresa_actual = get_empresa_actual(request)
    pedido = get_object_or_404(Pedido, id=pk, empresa=empresa_actual)

    # Limpiar nombre del vendedor (quitar @empresa si es necesario)
    vendedor_nombre = pedido.vendedor.get_full_name()
    if not vendedor_nombre:
        vendedor_nombre = pedido.vendedor.username.split('@')[0]

    context = {
        'pedido': pedido,
        'empresa': empresa_actual,
        'vendedor_nombre': vendedor_nombre,
    }
    return render(request, 'pedidos/imprimir_pedido.html', context)

@login_required(login_url='/login/')
@require_sales_permission('pedidos', 'registrar_pago', json_response=True)
def api_info_pago_pedido(request, pedido_id):
    """Devuelve los datos necesarios para el modal de pago de un pedido"""
    empresa_actual = get_empresa_actual(request)
    pedido = get_object_or_404(Pedido, id=pedido_id, empresa=empresa_actual)

    # Crédito activo vinculado al pedido
    from clientes.models import Credito
    credito_obj = Credito.objects.filter(pedido=pedido, saldo__gt=0).first()

    data = {
        'id': pedido.id,
        'cliente_nombre': pedido.cliente.nombre_completo,
        'rfc': pedido.cliente.rfc or '--',
        'fecha_pedido': pedido.fecha_creacion.strftime('%d/%m/%Y'),
        'total_pedido': float(pedido.total_pedido),
        'total_pagado': float(pedido.total_pagado),
        'saldo_pendiente': float(pedido.saldo_pendiente),
        'moneda_id': pedido.moneda.id if pedido.moneda else None,
        'moneda_siglas': pedido.moneda.siglas if pedido.moneda else 'MXN',
        'tipo_cambio_pedido': float(pedido.tipo_cambio or 1.0),
        'total_pedido_mxn': float(pedido.total_en_pesos),
        'total_pagado_mxn': float(pedido.total_pagado_en_pesos),
        'saldo_pendiente_mxn': float(pedido.saldo_pendiente_en_pesos),
        # Información de crédito activo
        'tiene_credito': credito_obj is not None,
        'saldo_credito': float(credito_obj.saldo) if credito_obj else 0,
        'monto_credito': float(credito_obj.monto_total) if credito_obj else 0,
    }
    return JsonResponse(data)


@login_required(login_url='/login/')
@require_sales_permission('pedidos', 'editar', json_response=True)
def api_detalle_pedido_edicion(request, pedido_id):
    """Devuelve JSON con la info del pedido para cargar el modal de edición"""
    empresa_actual = get_empresa_actual(request)
    pedido = get_object_or_404(Pedido, id=pedido_id, empresa=empresa_actual)

    if pedido.estado != 'borrador':
        return JsonResponse({'success': False, 'error': 'Solo se pueden editar pedidos en estado borrador.'})

    detalles = []
    for det in pedido.detalles.all():
        detalles.append({
            'producto_id': det.producto.id,
            'producto_nombre': det.producto.nombre,
            'cantidad': det.cantidad_solicitada,
            'precio_unitario': float(det.precio_unitario),
            'iva_porcentaje': float(det.producto.iva or 0),
            'subtotal': float(det.subtotal),
            'iva_monto': float(det.iva_monto),
            'total': float(det.total)
        })

    data = {
        'success': True,
        'id': pedido.id,
        'cliente_id': pedido.cliente.id,
        'cliente_nombre': pedido.cliente.razon_social or pedido.cliente.nombre_completo,
        'contacto_id': pedido.contacto.id if pedido.contacto else '',
        'fecha': pedido.fecha_creacion.strftime('%Y-%m-%d') if pedido.fecha_creacion else '',
        'notas': pedido.notas or '',
        'aplica_iva': pedido.aplica_iva,
        'centro_costo_id': pedido.centro_costo_id or '',
        'moneda_id': pedido.moneda_id or '',
        'tipo_cambio': float(pedido.tipo_cambio or 1.0),
        'detalles': detalles,
        'subtotal_total': float(pedido.calcular_subtotal),
        'iva_total': float(pedido.calcular_iva),
        'total': float(pedido.calcular_total)
    }
    return JsonResponse(data)

@login_required(login_url='/login/')
@transaction.atomic
@require_sales_permission('pedidos', 'editar', json_response=True)
def editar_pedido_ajax(request, pedido_id):
    """Actualiza un pedido existente"""
    empresa_actual = get_empresa_actual(request)
    pedido = get_object_or_404(Pedido, id=pedido_id, empresa=empresa_actual)

    if pedido.estado != 'borrador':
        return JsonResponse({'success': False, 'error': 'Solo se pueden editar pedidos en estado borrador.'})

    if request.method == 'POST':
        try:
            cliente_id = request.POST.get('cliente')
            contacto_id = request.POST.get('contacto')
            notas = request.POST.get('notas', '')

            if not cliente_id:
                return JsonResponse({'success': False, 'error': 'El cliente es obligatorio.'})

            cliente = get_object_or_404(Cliente, id=cliente_id, empresa=empresa_actual)
            contacto = None
            if contacto_id:
                contacto = get_object_or_404(ContactoCliente, id=contacto_id, cliente=cliente)

            # 1. Actualizar Cabecera
            pedido.cliente = cliente
            pedido.contacto = contacto
            pedido.notas = notas
            
            fecha_str = request.POST.get('fecha')
            if fecha_str:
                from django.utils.dateparse import parse_date
                from django.utils import timezone
                import datetime
                parsed_d = parse_date(fecha_str)
                if parsed_d:
                    if pedido.fecha_creacion:
                        local_dt = timezone.localtime(pedido.fecha_creacion)
                        orig_time = local_dt.time()
                    else:
                        orig_time = datetime.datetime.now().time()
                    
                    combined = datetime.datetime.combine(parsed_d, orig_time)
                    pedido.fecha_creacion = timezone.make_aware(combined, timezone.get_current_timezone())

            pedido.aplica_iva = request.POST.get('aplica_iva') == 'on'

            centro_costo_id = request.POST.get('centro_costo')
            if centro_costo_id:
                from centros_costos.models import CentroCosto
                pedido.centro_costo = CentroCosto.objects.filter(id=centro_costo_id, empresa=empresa_actual, activo=True).first()
            elif 'centro_costo' in request.POST:
                pedido.centro_costo = None

            if 'moneda' in request.POST or 'moneda_id' in request.POST:
                m_id = request.POST.get('moneda') or request.POST.get('moneda_id')
                from preferencias.models import Moneda
                pedido.moneda = Moneda.objects.filter(id=m_id, empresa=empresa_actual).first() if m_id else None

            if 'tipo_cambio' in request.POST:
                try:
                    pedido.tipo_cambio = Decimal(str(request.POST.get('tipo_cambio') or '1.0000'))
                except Exception:
                    pedido.tipo_cambio = Decimal('1.0000')

            pedido.save()

            # 2. Actualizar Detalles (Sustituir por los nuevos)
            # Nota: Si ya se reservó stock o algo más avanzado, esto debería ser más complejo.
            # Por simplicidad en este módulo, borramos y recreamos.
            pedido.detalles.all().delete()

            productos_ids = request.POST.getlist('producto_id[]')
            cantidades = request.POST.getlist('cantidad[]')
            precios = request.POST.getlist('precio_unitario[]')

            count = 0
            for prod_id, cant, prec in zip(productos_ids, cantidades, precios):
                if prod_id and prod_id != '':
                    producto_obj = get_object_or_404(Producto, id=prod_id, empresa=empresa_actual)
                    DetallePedido.objects.create(
                        pedido=pedido,
                        producto=producto_obj,
                        cantidad_solicitada=Decimal(str(cant)),
                        precio_unitario=Decimal(str(prec)),
                        estado_linea='pendiente'
                    )
                    count += 1
            
            if count == 0:
                raise Exception("Debes agregar al menos un producto al pedido.")

            crear_notificacion(
                empresa=empresa_actual,
                actor=request.user,
                mensaje=f'editó el pedido #{pedido.id:04d}',
                propietario=request.user
            )
            return JsonResponse({'success': True})

        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)})

    return JsonResponse({'success': False, 'error': 'Método no permitido'})

@login_required(login_url='/login/')
@transaction.atomic
@require_sales_permission('pedidos', 'reservar', json_response=True)
def cancelar_reserva(request, detalle_id):
    """
    Libera el stock reservado de un producto y regresa la línea a estado 'pendiente'.
    """
    from almacenes.models import Inventario
    
    empresa_actual = get_empresa_actual(request)
    detalle = get_object_or_404(DetallePedido, id=detalle_id)
    pedido = get_object_or_404(Pedido, id=detalle.pedido.id, empresa=empresa_actual)

    if detalle.estado_linea != 'reservado':
        return JsonResponse({'success': False, 'error': 'Esta línea no está reservada.'})

    # 1. Liberar la reserva física si no es servicio
    if detalle.producto.tipo != 'servicio':
        cantidad_a_liberar = detalle.cantidad_solicitada
        
        # Buscamos inventarios que tengan reservas para este producto
        inventarios_reserva = Inventario.objects.filter(
            producto=detalle.producto,
            empresa=empresa_actual,
            reservado__gt=0
        ).order_by('-reservado')

        for inv in inventarios_reserva:
            if cantidad_a_liberar <= 0:
                break
            
            puedo_liberar_aqui = inv.reservado
            if puedo_liberar_aqui >= cantidad_a_liberar:
                inv.reservado -= cantidad_a_liberar
                inv.save()
                cantidad_a_liberar = 0
            else:
                inv.reservado = 0
                inv.save()
                cantidad_a_liberar -= puedo_liberar_aqui

    # 2. Regresar estado a 'pendiente'
    detalle.estado_linea = 'pendiente'
    detalle.save()

    # 3. Si el pedido estaba como 'completo', regresarlo a 'confirmado'
    if pedido.estado == 'completo':
        pedido.estado = 'confirmado'
        pedido.save()

    return JsonResponse({'success': True, 'message': 'Reserva liberada correctamente. La partida vuelve a estar Pendiente.'})


# ==========================================================
# SECCIÓN: PORTAL ECOMMERCE / CATÁLOGO MÓVIL PARA CLIENTES
# ==========================================================
from django.views.decorators.http import require_POST
import urllib.parse
import re

def _obtener_lista_precio_activa_ecommerce(empresa):
    """Retorna la primera ListaPrecioCosto (tipo='precio', activo=True) activa por día/horario para la empresa."""
    from categorias.models import ListaPrecioCosto
    listas_precio = ListaPrecioCosto.objects.filter(empresa=empresa, tipo='precio', activo=True).order_by('nombre')
    for lista in listas_precio:
        if lista.esta_activa_ahora():
            return lista
    return None


def portal_ecommerce(request, slug_empresa):
    """
    Vista pública móvil/web tipo catálogo ecommerce para clientes de una empresa.
    Permite explorar productos por categoría en carruseles, buscar, filtrar por
    categoría/subcategoría/marca y levantar pedidos al carrito.
    Soporta múltiples sucursales con existencias de sus respectivos almacenes.
    """
    from panel.models import Empresa
    from preferencias.models import ConfiguracionEcommerce, Sucursal
    from core.models import Producto
    from almacenes.models import Almacen, Inventario
    from django.db.models import Sum

    empresa = get_object_or_404(Empresa, subdominio=slug_empresa, activa=True)
    if not empresa.modulo_ventas:
        return render(request, 'ecommerce/tienda_inactiva.html', {'empresa': empresa}, status=503)
    config_ecom, _ = ConfiguracionEcommerce.objects.get_or_create(empresa=empresa)

    if not config_ecom.activo:
        return render(request, 'ecommerce/tienda_inactiva.html', {'empresa': empresa}, status=503)

    # Obtener sucursales de la empresa
    sucursales = list(Sucursal.objects.filter(empresa=empresa).order_by('id'))
    sucursal_id_param = request.GET.get('sucursal_id')
    sucursal_seleccionada = None

    if sucursal_id_param:
        try:
            sucursal_seleccionada = next((s for s in sucursales if s.id == int(sucursal_id_param)), None)
        except (ValueError, TypeError):
            pass

    if not sucursal_seleccionada and sucursales:
        sucursal_seleccionada = sucursales[0]

    # Obtener productos activos de la empresa visibles en POS / E-commerce
    productos_qs = Producto.objects.filter(
        empresa=empresa,
        estado='activo',
        mostrar_en_pos=True
    ).order_by('nombre')

    # Mapeo de stock físico disponible por producto según almacenes de la sucursal seleccionada
    stock_map = {}
    almacenes_eval = None
    if sucursal_seleccionada:
        almacenes_suc = Almacen.objects.filter(empresa=empresa, sucursal=sucursal_seleccionada)
        if almacenes_suc.exists():
            almacenes_eval = almacenes_suc
            invs = Inventario.objects.filter(empresa=empresa, almacen__in=almacenes_suc).values('producto_id').annotate(
                total_disp=Sum('cantidad') - Sum('reservado')
            )
        else:
            almacenes_gen = Almacen.objects.filter(empresa=empresa, sucursal__isnull=True)
            if almacenes_gen.exists():
                almacenes_eval = almacenes_gen
                invs = Inventario.objects.filter(empresa=empresa, almacen__in=almacenes_gen).values('producto_id').annotate(
                    total_disp=Sum('cantidad') - Sum('reservado')
                )
            else:
                invs = Inventario.objects.filter(empresa=empresa).values('producto_id').annotate(
                    total_disp=Sum('cantidad') - Sum('reservado')
                )
    else:
        invs = Inventario.objects.filter(empresa=empresa).values('producto_id').annotate(
            total_disp=Sum('cantidad') - Sum('reservado')
        )

    for inv in invs:
        stock_map[inv['producto_id']] = float(max(0, inv['total_disp'] or 0))

    from decimal import Decimal

    lista_precio_activa = _obtener_lista_precio_activa_ecommerce(empresa)

    productos_list = []
    categorias_dict_counts = {}
    subcategorias_dict_counts = {}
    marcas_dict_counts = {}

    ocultar_sin_stock = bool(config_ecom.solo_con_stock or config_ecom.mostrar_solo_con_stock)

    for p in productos_qs:
        if p.tipo == 'servicio':
            disp = 9999
        else:
            disp = stock_map.get(p.id, 0)
            if p.es_descuento_directo_receta:
                disp_receta = float(p.calcular_stock_disponible_receta(almacenes=almacenes_eval))
                disp = max(disp, disp_receta)

        # Si la configuración oculta productos sin existencias
        if ocultar_sin_stock and disp <= 0:
            continue

        cat_nom = (p.categoria or 'General').strip()
        subcat_nom = (p.subcategoria or '').strip()
        marca_nom = (p.marca or '').strip()

        precio_base = Decimal(str(p.precio_venta or 0))
        if lista_precio_activa:
            precio_efectivo = lista_precio_activa.calcular_precio_producto(p)
        else:
            precio_efectivo = precio_base

        p_data = {
            'id': p.id,
            'nombre': p.nombre,
            'descripcion': p.descripcion or '',
            'clave': p.clave or '',
            'categoria': cat_nom,
            'subcategoria': subcat_nom,
            'marca': marca_nom,
            'precio_venta': float(precio_efectivo),
            'precio_base': float(precio_base),
            'tiene_descuento_lista': precio_efectivo < precio_base,
            'lista_precio_nombre': lista_precio_activa.nombre if lista_precio_activa else '',
            'imagen_url': p.imagen.url if p.imagen else '',
            'unidad_medida': p.get_unidad_medida_display() if hasattr(p, 'get_unidad_medida_display') else (p.unidad_medida or 'Pza'),
            'stock_disponible': float(disp),
            'tiene_stock': disp > 0,
            'permite_documentos': bool(p.permite_documentos),
        }
        productos_list.append(p_data)

        if cat_nom:
            categorias_dict_counts[cat_nom] = categorias_dict_counts.get(cat_nom, 0) + 1
        if subcat_nom:
            subcategorias_dict_counts[subcat_nom] = subcategorias_dict_counts.get(subcat_nom, 0) + 1
        if marca_nom:
            marcas_dict_counts[marca_nom] = marcas_dict_counts.get(marca_nom, 0) + 1

    # Identificar productos más vendidos (top 10 o los primeros con stock)
    top_vendidos_ids = list(
        DetallePedido.objects.filter(pedido__empresa=empresa)
        .values('producto_id')
        .annotate(total_cant=Sum('cantidad_solicitada'))
        .order_by('-total_cant')[:10]
        .values_list('producto_id', flat=True)
    )

    productos_mas_vendidos = []
    prod_dict = {p['id']: p for p in productos_list}
    if top_vendidos_ids:
        for pid in top_vendidos_ids:
            if pid in prod_dict:
                productos_mas_vendidos.append(prod_dict[pid])

    if len(productos_mas_vendidos) < 3:
        productos_mas_vendidos = [p for p in productos_list if p['tiene_stock']][:8]
        if not productos_mas_vendidos:
            productos_mas_vendidos = productos_list[:8]

    # Agrupar productos por categoría y subcategoría para los carruseles
    categorias_dict = {}
    for p in productos_list:
        cat = p['categoria']
        if cat not in categorias_dict:
            categorias_dict[cat] = []
        categorias_dict[cat].append(p)

    categorias_ordenadas = []
    for cat, prods in sorted(categorias_dict.items(), key=lambda x: x[0].lower()):
        subs_dict = {}
        for p in prods:
            sub = (p.get('subcategoria') or '').strip()
            if sub not in subs_dict:
                subs_dict[sub] = []
            subs_dict[sub].append(p)

        tiene_subcategorias = any(k != '' for k in subs_dict.keys())
        subcategorias_ordenadas = []
        for sub_key, sub_prods in sorted(
            subs_dict.items(),
            key=lambda x: (1, '') if x[0] == '' else (0, x[0].lower())
        ):
            subcategorias_ordenadas.append({
                'nombre': sub_key if sub_key else ('General' if tiene_subcategorias else ''),
                'productos': sub_prods,
                'total': len(sub_prods),
            })

        categorias_ordenadas.append({
            'nombre': cat,
            'productos': prods,
            'subcategorias': subcategorias_ordenadas,
            'tiene_subcategorias': tiene_subcategorias,
            'total': len(prods),
        })

    filtros_categorias = sorted([{'nombre': k, 'total': v} for k, v in categorias_dict_counts.items()], key=lambda x: x['nombre'].lower())
    filtros_subcategorias = sorted([{'nombre': k, 'total': v} for k, v in subcategorias_dict_counts.items()], key=lambda x: x['nombre'].lower())
    filtros_marcas = sorted([{'nombre': k, 'total': v} for k, v in marcas_dict_counts.items()], key=lambda x: x['nombre'].lower())

    contexto = {
        'empresa': empresa,
        'config_ecom': config_ecom,
        'sucursales': sucursales,
        'sucursal_seleccionada': sucursal_seleccionada,
        'sucursal_seleccionada_id': sucursal_seleccionada.id if sucursal_seleccionada else None,
        'tiene_multiples_sucursales': len(sucursales) > 1,
        'productos_json': json.dumps(productos_list),
        'productos_mas_vendidos': productos_mas_vendidos,
        'categorias_catalogo': categorias_ordenadas,
        'filtros_categorias': filtros_categorias,
        'filtros_subcategorias': filtros_subcategorias,
        'filtros_marcas': filtros_marcas,
        'total_productos': len(productos_list),
        'lista_precio_activa': lista_precio_activa,
    }
    return render(request, 'ecommerce/portal_cliente.html', contexto)


@csrf_exempt
@require_POST
def crear_pedido_ecommerce_ajax(request, slug_empresa):
    """
    Endpoint público para levantar un pedido desde el catálogo Ecommerce.
    Crea o vincula el Cliente por número de teléfono para conservar histórico,
    registra el Pedido en estado 'borrador', y sus líneas de DetallePedido.
    """
    from panel.models import Empresa
    from preferencias.models import ConfiguracionEcommerce, Sucursal
    from clientes.models import Cliente
    from core.models import Producto
    from django.contrib.auth.models import User
    from decimal import Decimal

    empresa = get_object_or_404(Empresa, subdominio=slug_empresa, activa=True)
    if not empresa.modulo_ventas:
        return JsonResponse({'success': False, 'error': 'El módulo de ventas no está habilitado.'}, status=403)
    config_ecom, _ = ConfiguracionEcommerce.objects.get_or_create(empresa=empresa)

    if not config_ecom.activo:
        return JsonResponse({'success': False, 'error': 'El portal de pedidos está temporalmente desactivado.'}, status=403)

    try:
        if request.content_type and 'multipart/form-data' in request.content_type:
            payload_raw = request.POST.get('payload', '')
            data = json.loads(payload_raw) if payload_raw else {}
        else:
            data = json.loads(request.body)
    except Exception:
        return JsonResponse({'success': False, 'error': 'Datos de pedido inválidos.'}, status=400)

    cliente_nombre = data.get('nombre', '').strip()
    cliente_telefono = data.get('telefono', '').strip()
    cliente_email = data.get('email', '').strip()
    fecha_recoleccion_raw = data.get('fecha_recoleccion', '').strip()
    notas_entrega = data.get('notas', '').strip()
    items = data.get('items', [])

    if not cliente_nombre:
        return JsonResponse({'success': False, 'error': 'Por favor ingresa tu nombre completo.'}, status=400)
    if not cliente_telefono:
        return JsonResponse({'success': False, 'error': 'Por favor ingresa un número de teléfono celular.'}, status=400)
    if not fecha_recoleccion_raw:
        return JsonResponse({'success': False, 'error': 'Por favor selecciona la fecha y hora de recolección.'}, status=400)
    if not items or len(items) == 0:
        return JsonResponse({'success': False, 'error': 'El carrito está vacío. Agrega al menos un producto.'}, status=400)

    # Formatear fecha y hora de recolección
    fecha_recoleccion_display = ''
    if fecha_recoleccion_raw:
        try:
            from datetime import datetime
            dt_rec = datetime.fromisoformat(fecha_recoleccion_raw.replace('Z', ''))
            fecha_recoleccion_display = dt_rec.strftime('%d/%m/%Y %H:%M hrs')
        except Exception:
            fecha_recoleccion_display = fecha_recoleccion_raw

    telefono_limpio = re.sub(r'[^\d]', '', cliente_telefono)
    if len(telefono_limpio) < 7:
        return JsonResponse({'success': False, 'error': 'Por favor ingresa un número de teléfono válido.'}, status=400)

    with transaction.atomic():
        # 1. Buscar si ya existe el Cliente por teléfono en esta Empresa
        cliente_obj = Cliente.objects.filter(
            empresa=empresa
        ).filter(
            Q(telefono=cliente_telefono) | Q(telefono=telefono_limpio)
        ).first()

        if not cliente_obj:
            partes = cliente_nombre.split(' ', 1)
            nom = partes[0]
            ape = partes[1] if len(partes) > 1 else ''

            cliente_obj = Cliente.objects.create(
                nombre=nom,
                apellidos=ape,
                razon_social=cliente_nombre,
                telefono=telefono_limpio,
                email=cliente_email if cliente_email else None,
                empresa=empresa,
                estado='activo',
                tipo='cliente_nuevo',
                relacion='directo'
            )
        else:
            if not cliente_obj.razon_social and not cliente_obj.nombre:
                cliente_obj.razon_social = cliente_nombre
                cliente_obj.save(update_fields=['razon_social'])

        # 2. Asignar sucursal y vendedor
        sucursal_id_req = data.get('sucursal_id')
        sucursal = None
        if sucursal_id_req:
            try:
                sucursal = Sucursal.objects.filter(empresa=empresa, id=int(sucursal_id_req)).first()
            except Exception:
                pass
        if not sucursal:
            sucursal = Sucursal.objects.filter(empresa=empresa).first()

        vendedor = User.objects.filter(username__contains=f"@{empresa.subdominio}").first()
        if not vendedor:
            vendedor = User.objects.filter(is_superuser=True).first() or User.objects.first()

        # Evaluar lista de precios activa por día/horario en el momento del pedido
        lista_precio_activa = _obtener_lista_precio_activa_ecommerce(empresa)

        # 3. Crear cabecera de Pedido
        notas_completas = f"🛍️ Pedido levantado desde Portal Ecommerce.\nCliente: {cliente_nombre}\nTeléfono: {cliente_telefono}"
        if sucursal:
            notas_completas += f"\n🏢 Sucursal de Compra / Recolección: {sucursal.nombre}"
        if lista_precio_activa:
            notas_completas += f"\n🏷️ Lista de Precios Aplicada: {lista_precio_activa.nombre}"
        if fecha_recoleccion_display:
            notas_completas += f"\n📅 Fecha de Recolección: {fecha_recoleccion_display}"
        if cliente_email:
            notas_completas += f"\nCorreo: {cliente_email}"
        if notas_entrega:
            notas_completas += f"\n💬 Comentarios:\n{notas_entrega}"

        pedido = Pedido.objects.create(
            cliente=cliente_obj,
            vendedor=vendedor,
            empresa=empresa,
            sucursal=sucursal,
            estado='borrador',
            canal='ecommerce',
            notas=notas_completas,
            aplica_iva=True
        )

        total_items_creados = 0
        total_monto = Decimal('0.00')
        resumen_texto_whatsapp = []
        productos_en_pedido = {}

        for item in items:
            prod_id = item.get('id')
            cant = Decimal(str(item.get('cantidad', 1)))
            if cant <= 0:
                continue

            producto = Producto.objects.filter(id=prod_id, empresa=empresa, estado='activo', mostrar_en_pos=True).first()
            if not producto:
                continue

            if (config_ecom.solo_con_stock or config_ecom.mostrar_solo_con_stock) and producto.tipo != 'servicio':
                almacenes_suc = Almacen.objects.filter(empresa=empresa, sucursal=sucursal) if sucursal else Almacen.objects.none()
                if almacenes_suc.exists():
                    inv_cant = Inventario.objects.filter(producto=producto, almacen__in=almacenes_suc).aggregate(
                        disp=Sum('cantidad') - Sum('reservado')
                    )['disp'] or 0
                else:
                    inv_cant = Inventario.objects.filter(producto=producto, empresa=empresa).aggregate(
                        disp=Sum('cantidad') - Sum('reservado')
                    )['disp'] or 0

                stock_disp = max(0, inv_cant)
                if producto.es_descuento_directo_receta:
                    stock_rec = producto.calcular_stock_disponible_receta(
                        almacenes=almacenes_suc if almacenes_suc.exists() else None
                    )
                    stock_disp = max(Decimal(str(stock_disp)), stock_rec)
                if cant > stock_disp:
                    return JsonResponse({
                        'success': False, 
                        'error': f'Stock insuficiente en sucursal "{sucursal.nombre if sucursal else "seleccionada"}" para "{producto.nombre}". Existencia disponible: {stock_disp}.'
                    }, status=400)

            if lista_precio_activa:
                precio_unit = lista_precio_activa.calcular_precio_producto(producto)
            else:
                precio_unit = Decimal(str(producto.precio_venta or 0))
            subtotal_linea = precio_unit * Decimal(cant)
            total_monto += subtotal_linea

            DetallePedido.objects.create(
                pedido=pedido,
                producto=producto,
                cantidad_solicitada=cant,
                precio_unitario=precio_unit,
                estado_linea='pendiente'
            )
            productos_en_pedido[producto.id] = producto
            total_items_creados += 1
            resumen_texto_whatsapp.append(f"• {cant}x {producto.nombre} - ${subtotal_linea:,.2f}")

        if total_items_creados == 0:
            transaction.set_rollback(True)
            return JsonResponse({'success': False, 'error': 'No se pudo agregar ningún producto válido.'}, status=400)

        # Guardar documentos adjuntos enviados desde E-commerce (aislados por carpeta del tenant)
        documentos_guardados = 0
        if request.FILES:
            for field_key in request.FILES.keys():
                prod_doc = None
                if field_key.startswith('doc_prod_'):
                    try:
                        pid_doc = int(field_key.replace('doc_prod_', '').strip())
                        prod_doc = productos_en_pedido.get(pid_doc)
                    except (ValueError, TypeError):
                        prod_doc = None
                # Validar que el producto permita documentos (o que algún producto del pedido los permita)
                if prod_doc and not prod_doc.permite_documentos:
                    continue
                if not prod_doc and not any(p_obj.permite_documentos for p_obj in productos_en_pedido.values()):
                    continue

                for up_file in request.FILES.getlist(field_key):
                    doc_obj, err_doc = _validar_y_guardar_documento_pedido(
                        pedido=pedido,
                        empresa=empresa,
                        uploaded_file=up_file,
                        producto=prod_doc,
                        origen='ecommerce',
                        usuario=None,
                    )
                    if err_doc:
                        transaction.set_rollback(True)
                        return JsonResponse({'success': False, 'error': err_doc}, status=400)
                    documentos_guardados += 1

            if documentos_guardados > 0:
                pedido.notas = (pedido.notas or '') + f"\n📎 Documentos adjuntos: {documentos_guardados}"
                pedido.save(update_fields=['notas'])

        telefono_negocio = empresa.telefono_contacto or ''
        telefono_negocio_limpio = re.sub(r'[^\d]', '', telefono_negocio)

        items_msg = "\n".join(resumen_texto_whatsapp)
        folio_str = f"PED-{pedido.id:05d}"
        msg_wa = (
            f"¡Hola {empresa.nombre}! Acabo de levantar un pedido en su catálogo en línea:\n\n"
            f"📋 *Folio:* {folio_str}\n"
            f"👤 *Cliente:* {cliente_nombre}\n"
            f"📱 *Teléfono:* {cliente_telefono}\n"
        )
        if sucursal:
            msg_wa += f"🏢 *Sucursal:* {sucursal.nombre}\n"
        if fecha_recoleccion_display:
            msg_wa += f"📅 *Fecha de Recolección:* {fecha_recoleccion_display}\n"
        msg_wa += (
            f"\n*Productos solicitados:*\n{items_msg}\n\n"
            f"💰 *Total estimado:* ${pedido.total_pedido:,.2f}\n"
        )
        if notas_entrega:
            msg_wa += f"💬 *Comentarios:* {notas_entrega}\n"

        msg_wa_encoded = urllib.parse.quote(msg_wa)
        whatsapp_url = ""
        if telefono_negocio_limpio:
            whatsapp_url = f"https://wa.me/{telefono_negocio_limpio}?text={msg_wa_encoded}"
        else:
            whatsapp_url = f"https://api.whatsapp.com/send?text={msg_wa_encoded}"

        # Preparación de datos para el Ticket estilo POS
        direccion_partes = []
        if empresa.calle:
            direccion_partes.append(f"{empresa.calle} {empresa.numero or ''}".strip())
        if empresa.colonia:
            direccion_partes.append(empresa.colonia)
        if empresa.cp:
            direccion_partes.append(f"C.P. {empresa.cp}")
        if empresa.estado:
            direccion_partes.append(empresa.estado)
        empresa_dir_str = ", ".join(direccion_partes) if direccion_partes else ""

        items_ticket = []
        for det in pedido.detalles.all():
            u_med = ''
            if hasattr(det.producto, 'unidad_medida') and det.producto.unidad_medida:
                u_med = det.producto.unidad_medida.codigo if hasattr(det.producto.unidad_medida, 'codigo') else str(det.producto.unidad_medida)
            items_ticket.append({
                'nombre': det.producto.nombre,
                'cantidad': float(det.cantidad_solicitada),
                'unidad_medida': u_med,
                'precio_unitario': float(det.precio_unitario),
                'subtotal': float(det.subtotal)
            })

        subtotal_calc = float(pedido.calcular_subtotal)
        iva_calc = float(pedido.calcular_iva) if pedido.aplica_iva else 0.0
        total_calc = float(pedido.total_pedido)

        sucursal_dir = ""
        if sucursal:
            s_parts = []
            if sucursal.calle:
                s_parts.append(f"{sucursal.calle} {sucursal.numero_exterior or ''}".strip())
            if sucursal.colonia:
                s_parts.append(sucursal.colonia)
            if sucursal.ciudad:
                s_parts.append(sucursal.ciudad)
            sucursal_dir = ", ".join(s_parts)

        ticket_data = {
            'empresa_nombre': (empresa.nombre or '').upper(),
            'sucursal': (sucursal.nombre if sucursal else 'E-COMMERCE').upper(),
            'empresa_direccion': sucursal_dir or empresa_dir_str,
            'empresa_telefono': empresa.telefono_contacto or '',
            'folio': folio_str,
            'fecha_hora': pedido.fecha_creacion.strftime('%d/%m/%Y %H:%M'),
            'cliente_nombre': cliente_nombre.upper(),
            'cliente_telefono': cliente_telefono,
            'fecha_recoleccion': fecha_recoleccion_display,
            'items': items_ticket,
            'subtotal': subtotal_calc,
            'iva': iva_calc,
            'aplica_iva': pedido.aplica_iva,
            'total': total_calc,
            'ticket_url': f"/ecommerce/{slug_empresa}/ticket/{pedido.id}/"
        }

        # Notificación automática por Telegram al confirmar transacción (filtrada por sucursal del pedido)
        from preferencias.telegram_utils import notificar_pedido_ecommerce_telegram
        _tg_items = list(items_ticket)
        _tg_total = total_calc
        _tg_lista_nombre = lista_precio_activa.nombre if lista_precio_activa else ''
        transaction.on_commit(lambda: notificar_pedido_ecommerce_telegram(
            empresa=empresa,
            sucursal=sucursal,
            folio=folio_str,
            cliente_nombre=cliente_nombre,
            cliente_telefono=cliente_telefono,
            fecha_recoleccion=fecha_recoleccion_display,
            items_resumen=_tg_items,
            total_pedido=_tg_total,
            comentarios=notas_entrega,
            lista_precio_nombre=_tg_lista_nombre,
            async_send=True,
        ))

        return JsonResponse({
            'success': True,
            'pedido_id': pedido.id,
            'folio': folio_str,
            'total': total_calc,
            'whatsapp_url': whatsapp_url,
            'cliente_nombre': cliente_nombre,
            'documentos_count': documentos_guardados,
            'ticket': ticket_data
        })


def ticket_pedido_ecommerce(request, slug_empresa, pedido_id):
    """
    Vista pública para visualizar o imprimir el ticket de un pedido levantado en ecommerce.
    Toma de referencia el diseño y estructura del ticket del punto de venta (POS).
    """
    import re
    from panel.models import Empresa
    empresa = get_object_or_404(Empresa, subdominio=slug_empresa, activa=True)
    pedido = get_object_or_404(Pedido, id=pedido_id, empresa=empresa)

    items_preparados = []
    for d in pedido.detalles.all():
        u_medida = ''
        if hasattr(d.producto, 'unidad_medida') and d.producto.unidad_medida:
            u_medida = d.producto.unidad_medida.codigo if hasattr(d.producto.unidad_medida, 'codigo') else str(d.producto.unidad_medida)
        items_preparados.append({
            'nombre_producto': d.producto.nombre,
            'cantidad': d.cantidad_solicitada,
            'unidad_medida': u_medida,
            'precio_unitario': d.precio_unitario,
            'subtotal': d.subtotal,
        })

    telefono_cliente = pedido.cliente.telefono if pedido.cliente else ''
    if not telefono_cliente and pedido.notas:
        m = re.search(r'Teléfono:\s*([^\n\r]+)', pedido.notas)
        if m:
            telefono_cliente = m.group(1).strip()

    fecha_recoleccion = ''
    if pedido.notas:
        m_rec = re.search(r'Fecha de Recolección:\s*([^\n\r]+)', pedido.notas)
        if m_rec:
            fecha_recoleccion = m_rec.group(1).strip()

    context = {
        'pedido': pedido,
        'empresa': empresa,
        'telefono_cliente': telefono_cliente,
        'fecha_recoleccion': fecha_recoleccion,
        'items': items_preparados,
    }
    return render(request, 'ecommerce/ticket_pedido.html', context)


# ==========================================
# DOCUMENTOS DE PEDIDOS (MULTI-TENANT)
# ==========================================
ALLOWED_PEDIDO_DOC_EXTS = {'.pdf', '.doc', '.docx', '.jpg', '.jpeg', '.png', '.gif', '.webp', '.bmp'}
MAX_PEDIDO_DOC_SIZE_BYTES = 15 * 1024 * 1024  # 15 MB


def _validar_y_guardar_documento_pedido(pedido, empresa, uploaded_file, producto=None, origen='interno', usuario=None):
    """
    Valida extensión (PDF, Word o Imagen), tamaño máximo y cuota de disco del tenant,
    y guarda el DocumentoPedido dentro de protected_media/tenants/<subdominio>/pedidos/pedido_<id>/.
    """
    if not uploaded_file:
        return None, 'No se recibió ningún archivo.'

    nombre_orig = os.path.basename(uploaded_file.name or 'documento')
    _, ext = os.path.splitext(nombre_orig)
    ext_lower = ext.lower()

    if ext_lower not in ALLOWED_PEDIDO_DOC_EXTS:
        return None, f'Formato no permitido ({nombre_orig}). Solo se aceptan PDF, Word (.doc, .docx) o imágenes.'

    if uploaded_file.size > MAX_PEDIDO_DOC_SIZE_BYTES:
        return None, f'El archivo "{nombre_orig}" excede el tamaño máximo permitido de 15 MB.'

    # Validar cuota de disco del tenant
    try:
        from panel.views import calcular_uso_disco_mb
        uso_actual = calcular_uso_disco_mb(empresa)
        size_mb = uploaded_file.size / (1024 * 1024)
        limite_mb = getattr(empresa, 'limite_espacio_disco', 0) or 0
        if limite_mb > 0 and (uso_actual + size_mb) > limite_mb:
            return None, f'Límite de espacio en disco excedido ({limite_mb} MB). No es posible subir "{nombre_orig}".'
    except Exception:
        pass

    doc = DocumentoPedido.objects.create(
        pedido=pedido,
        empresa=empresa,
        producto=producto,
        archivo=uploaded_file,
        nombre_original=nombre_orig,
        extension=ext_lower.lstrip('.'),
        tamano=uploaded_file.size or 0,
        origen=origen,
        subido_por=usuario,
    )
    return doc, None


def _serializar_documento_pedido(doc):
    ext = (doc.extension or '').lower()
    if ext == 'pdf':
        tipo_archivo = 'pdf'
    elif ext in ('doc', 'docx'):
        tipo_archivo = 'word'
    elif ext in ('jpg', 'jpeg', 'png', 'gif', 'webp', 'bmp'):
        tipo_archivo = 'imagen'
    else:
        tipo_archivo = 'otro'

    puede_previsualizar = tipo_archivo in ('pdf', 'imagen')
    return {
        'id': doc.id,
        'nombre_original': doc.nombre_original,
        'extension': ext,
        'tipo_archivo': tipo_archivo,
        'tamano': doc.tamano,
        'origen': doc.origen,
        'origen_display': doc.get_origen_display(),
        'producto_id': doc.producto_id,
        'producto_nombre': doc.producto.nombre if doc.producto else '',
        'subido_por': (doc.subido_por.get_full_name() or doc.subido_por.username) if doc.subido_por else 'Cliente E-commerce',
        'fecha_subida': timezone.localtime(doc.fecha_subida).strftime('%d/%m/%Y %H:%M') if doc.fecha_subida else '',
        'puede_previsualizar': puede_previsualizar,
        'url_descargar': f'/pedidos/documentos/{doc.id}/descargar/',
        'url_ver': f'/pedidos/documentos/{doc.id}/descargar/?inline=1',
    }


@login_required(login_url='/login/')
@require_sales_permission('pedidos', 'ver', json_response=True)
def api_documentos_pedido(request, pedido_id):
    """Lista los documentos adjuntos de un pedido perteneciente a la empresa activa."""
    empresa_actual = get_empresa_actual(request)
    if not empresa_actual:
        return JsonResponse({'success': False, 'error': 'Empresa no identificada.'}, status=403)

    pedido = get_object_or_404(Pedido, id=pedido_id, empresa=empresa_actual)
    docs = DocumentoPedido.objects.filter(pedido=pedido, empresa=empresa_actual).select_related('producto', 'subido_por')

    # Artículos del pedido para permitir vincular un documento al subirlo manualmente
    articulos_pedido = []
    seen_prods = set()
    for det in pedido.detalles.select_related('producto').all():
        if det.producto_id and det.producto_id not in seen_prods:
            seen_prods.add(det.producto_id)
            articulos_pedido.append({
                'id': det.producto_id,
                'nombre': det.producto.nombre,
            })

    return JsonResponse({
        'success': True,
        'pedido_id': pedido.id,
        'folio': f'PED-{pedido.id:05d}',
        'cliente': pedido.cliente.razon_social if (pedido.cliente and pedido.cliente.razon_social) else (f'{pedido.cliente.nombre} {pedido.cliente.apellidos}'.strip() if pedido.cliente else ''),
        'articulos': articulos_pedido,
        'documentos': [_serializar_documento_pedido(d) for d in docs],
    })


@login_required(login_url='/login/')
@require_sales_permission('pedidos', 'ver', json_response=True)
@require_POST
def subir_documento_pedido_ajax(request, pedido_id):
    """Sube uno o varios documentos (PDF, Word, Imagen) a un pedido dentro de la carpeta del tenant."""
    empresa_actual = get_empresa_actual(request)
    if not empresa_actual:
        return JsonResponse({'success': False, 'error': 'Empresa no identificada.'}, status=403)

    pedido = get_object_or_404(Pedido, id=pedido_id, empresa=empresa_actual)
    archivos = request.FILES.getlist('archivos') or request.FILES.getlist('archivo')
    if not archivos:
        return JsonResponse({'success': False, 'error': 'Selecciona al menos un archivo para subir.'}, status=400)

    producto_obj = None
    producto_id = request.POST.get('producto_id', '').strip()
    if producto_id:
        producto_obj = Producto.objects.filter(id=producto_id, empresa=empresa_actual).first()

    creados = []
    with transaction.atomic():
        for f in archivos:
            doc, err = _validar_y_guardar_documento_pedido(
                pedido=pedido,
                empresa=empresa_actual,
                uploaded_file=f,
                producto=producto_obj,
                origen='interno',
                usuario=request.user,
            )
            if err:
                transaction.set_rollback(True)
                return JsonResponse({'success': False, 'error': err}, status=400)
            creados.append(_serializar_documento_pedido(doc))

    total_docs = DocumentoPedido.objects.filter(pedido=pedido, empresa=empresa_actual).count()
    return JsonResponse({
        'success': True,
        'documentos_agregados': creados,
        'total_documentos': total_docs,
    })


@login_required(login_url='/login/')
@require_sales_permission('pedidos', 'ver')
def descargar_documento_pedido(request, doc_id):
    """Descarga o previsualiza (?inline=1) un documento de pedido validando aislamiento multi-tenant."""
    empresa_actual = get_empresa_actual(request)
    if not empresa_actual:
        raise Http404('Empresa no encontrada.')

    doc = get_object_or_404(DocumentoPedido, id=doc_id, empresa=empresa_actual)
    if not doc.archivo or not os.path.isfile(doc.archivo.path):
        raise Http404('El archivo físico no existe en el servidor.')

    inline = request.GET.get('inline') == '1'
    content_type, _ = mimetypes.guess_type(doc.nombre_original or doc.archivo.path)
    content_type = content_type or 'application/octet-stream'

    response = FileResponse(
        open(doc.archivo.path, 'rb'),
        as_attachment=not inline,
        filename=doc.nombre_original,
        content_type=content_type,
    )
    return response


@login_required(login_url='/login/')
@require_sales_permission('pedidos', 'ver', json_response=True)
@require_POST
def eliminar_documento_pedido_ajax(request, doc_id):
    """Elimina un documento adjunto de un pedido (BD y archivo físico en carpeta del tenant)."""
    empresa_actual = get_empresa_actual(request)
    if not empresa_actual:
        return JsonResponse({'success': False, 'error': 'Empresa no identificada.'}, status=403)

    doc = get_object_or_404(DocumentoPedido, id=doc_id, empresa=empresa_actual)
    pedido_id = doc.pedido_id
    doc.delete()
    total_docs = DocumentoPedido.objects.filter(pedido_id=pedido_id, empresa=empresa_actual).count()
    return JsonResponse({
        'success': True,
        'pedido_id': pedido_id,
        'total_documentos': total_docs,
    })



