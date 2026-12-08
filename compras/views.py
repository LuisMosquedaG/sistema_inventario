from django.shortcuts import render, redirect, get_object_or_404
from django.http import JsonResponse, HttpResponse
from django.core.paginator import Paginator
from django.contrib.auth.decorators import login_required
from django.db import transaction
from decimal import Decimal
import openpyxl
from datetime import datetime
from proveedores.models import Proveedor
from .models import OrdenCompra, DetalleCompra, HistorialOrdenCompra
from core.models import Producto
from almacenes.models import Almacen
from preferencias.models import Moneda
from centros_costos.models import CentroCosto
from django.utils import timezone
from .services import crear_orden_compra_servicio
from panel.models import Empresa
from notificaciones.utils import crear_notificacion

def get_empresa_actual(request):
    """Detecta la empresa basándose en el username del usuario logueado."""
    username = request.user.username
    if '@' in username:
        subdominio = username.split('@')[1]
        try:
            return Empresa.objects.get(subdominio=subdominio)
        except Empresa.DoesNotExist:
            return None
    return None

import xml.etree.ElementTree as ET
from proveedores.models import MapeoProductoProveedor

from preferencias.permissions import (
    get_granular_purchase_permissions, 
    get_empresa_actual,
    require_purchase_permission
)

@login_required
@require_purchase_permission('ordenes_compra', 'CargasXML', json_response=True)
def analizar_xml_compra_ajax(request):
    if request.method == 'POST' and request.FILES.get('xml_file'):
        empresa_actual = get_empresa_actual(request)
        xml_file = request.FILES['xml_file']
        
        try:
            tree = ET.parse(xml_file)
            root = tree.getroot()
            
            # Detectar versión
            version = root.get('Version')
            prefix = '{http://www.sat.gob.mx/cfd/4}' if version == '4.0' else '{http://www.sat.gob.mx/cfd/3}'
            
            # 1. Datos del Emisor (Proveedor)
            emisor = root.find(f'{prefix}Emisor')
            rfc_emisor = emisor.get('Rfc')
            nombre_emisor = emisor.get('Nombre')
            
            # 2. Validar Proveedor en Sistema
            proveedor = Proveedor.objects.filter(rfc__iexact=rfc_emisor, empresa=empresa_actual).first()
            
            # 3. Conceptos
            conceptos_list = []
            conceptos_node = root.find(f'{prefix}Conceptos')
            subtotal_xml = Decimal(root.get('SubTotal', '0'))
            total_xml = Decimal(root.get('Total', '0'))
            
            for c in conceptos_node.findall(f'{prefix}Concepto'):
                clave_prod_serv = c.get('ClaveProdServ')
                no_id = c.get('NoIdentificacion') or clave_prod_serv
                desc = c.get('Descripcion')
                cant = Decimal(c.get('Cantidad', '0'))
                valor_u = Decimal(c.get('ValorUnitario', '0'))
                importe = Decimal(c.get('Importe', '0'))
                
                # Buscar mapeo previo
                mapeo = MapeoProductoProveedor.objects.filter(
                    empresa=empresa_actual,
                    proveedor=proveedor,
                    clave_proveedor=no_id
                ).first() if proveedor else None
                
                producto_id = mapeo.producto.id if mapeo else None
                producto_nombre = mapeo.producto.nombre if mapeo else None
                
                # Si no hay mapeo, intentar buscar por clave exacta en Producto
                if not producto_id:
                    p_exacto = Producto.objects.filter(clave=no_id, empresa=empresa_actual).first()
                    if p_exacto:
                        producto_id = p_exacto.id
                        producto_nombre = p_exacto.nombre

                conceptos_list.append({
                    'clave_proveedor': no_id,
                    'descripcion_proveedor': desc,
                    'cantidad': float(cant),
                    'precio_unitario': float(valor_u),
                    'subtotal': float(importe),
                    'producto_id': producto_id,
                    'producto_nombre': producto_nombre
                })

            data = {
                'success': True,
                'version': version,
                'proveedor': {
                    'rfc': rfc_emisor,
                    'nombre': nombre_emisor,
                    'existe': proveedor is not None,
                    'id': proveedor.id if proveedor else None
                },
                'conceptos': conceptos_list,
                'subtotal': float(subtotal_xml),
                'total': float(total_xml),
                'iva': float(total_xml - subtotal_xml)
            }
            return JsonResponse(data)

        except Exception as e:
            return JsonResponse({'success': False, 'error': f"Error al leer XML: {str(e)}"})
            
    return JsonResponse({'success': False, 'error': 'Solicitud inválida'})

@login_required
@require_purchase_permission('ordenes_compra', 'CargasXML', json_response=True)
@transaction.atomic
def confirmar_xml_compra_ajax(request):
    if request.method == 'POST':
        empresa_actual = get_empresa_actual(request)
        import json
        data = json.loads(request.body)
        
        rfc_prov = data.get('rfc_prov')
        nombre_prov = data.get('nombre_prov')
        conceptos = data.get('conceptos', [])
        
        # 1. Obtener o Crear Proveedor
        proveedor = Proveedor.objects.filter(rfc__iexact=rfc_prov, empresa=empresa_actual).first()
        if not proveedor:
            proveedor = Proveedor.objects.create(
                empresa=empresa_actual,
                rfc=rfc_prov.upper(),
                razon_social=nombre_prov,
                estado='activo'
            )
        
        # 2. Crear Orden de Compra
        moneda_mxn = Moneda.objects.filter(siglas='MXN', empresa=empresa_actual).first()
        
        oc = OrdenCompra.objects.create(
            empresa=empresa_actual,
            proveedor=proveedor,
            usuario=request.user,
            estado='borrador',
            moneda=moneda_mxn,
            tipo_cambio=Decimal('1.0000')
        )
        
        # 3. Procesar Conceptos y Mapeos
        for c in conceptos:
            prod_id = c.get('producto_id')
            if not prod_id:
                return JsonResponse({'success': False, 'error': f"Falta asignar producto para: {c.get('descripcion_proveedor')}"})
            
            producto = get_object_or_404(Producto, id=prod_id, empresa=empresa_actual)
            
            # Guardar/Actualizar Mapeo
            clave_p = c.get('clave_proveedor')
            MapeoProductoProveedor.objects.update_or_create(
                empresa=empresa_actual,
                proveedor=proveedor,
                clave_proveedor=clave_p,
                defaults={
                    'producto': producto,
                    'descripcion_proveedor': c.get('descripcion_proveedor')
                }
            )
            
            # Crear Detalle OC
            DetalleCompra.objects.create(
                orden_compra=oc,
                producto=producto,
                cantidad=int(float(c.get('cantidad', 0))),
                precio_costo=Decimal(str(c.get('precio_unitario', 0)))
            )
            
        return JsonResponse({'success': True, 'message': f'Orden de Compra OC-{oc.id:04d} creada correctamente.'})
        
    return JsonResponse({'success': False, 'error': 'Método no permitido'})

@login_required(login_url='/login/')
@require_purchase_permission('ordenes_compra', 'crear')
def descargar_plantilla_compras(request):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Plantilla Compras"
    
    # Encabezados: Referencia ayuda a agrupar productos en una misma orden de compra
    headers = [
        'Referencia (Ej: OC-001)', 'Proveedor (Nombre o ID)', 'Almacen Destino (Nombre o ID)',
        'Moneda (Siglas)', 'Producto (Nombre o ID)', 'Cantidad', 'Costo Unitario', 'Notas'
    ]
    
    ws.append(headers)
    
    # Ajustar ancho de columnas
    for col_idx, header in enumerate(headers, 1):
        ws.column_dimensions[openpyxl.utils.get_column_letter(col_idx)].width = len(header) + 5

    response = HttpResponse(content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response['Content-Disposition'] = 'attachment; filename="Plantilla_Compras.xlsx"'
    wb.save(response)
    return response

@login_required(login_url='/login/')
@require_purchase_permission('ordenes_compra', 'crear', json_response=True)
def importar_compras_ajax(request):
    if request.method == 'POST' and request.FILES.get('archivo_compras'):
        empresa_actual = get_empresa_actual(request)
        excel_file = request.FILES['archivo_compras']
        
        try:
            wb = openpyxl.load_workbook(excel_file)
            ws = wb.active
            rows = list(ws.iter_rows(values_only=True))
            
            if len(rows) < 2:
                return JsonResponse({'success': False, 'error': 'El archivo está vacío.'})
            
            data_rows = rows[1:]
            
            # Agrupar por Referencia
            compras_data = {}
            for idx, row in enumerate(data_rows, start=2):
                if not any(row): continue
                ref = str(row[0] or f"TEMP-{idx}").strip()
                if ref not in compras_data:
                    compras_data[ref] = {
                        'prov_input': str(row[1] or '').strip(),
                        'alm_input': str(row[2] or '').strip(),
                        'moneda_input': str(row[3] or '').strip(),
                        'notas': str(row[7] or '').strip(),
                        'items': []
                    }
                compras_data[ref]['items'].append({
                    'prod_input': str(row[4] or '').strip(),
                    'cantidad': row[5] or 1,
                    'costo': row[6] or 0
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

                for ref, data in compras_data.items():
                    try:
                        # Buscar Proveedor
                        proveedor = None
                        if data['prov_input'].isdigit():
                            proveedor = Proveedor.objects.filter(id=int(data['prov_input']), empresa=empresa_actual).first()
                        if not proveedor:
                            proveedor = Proveedor.objects.filter(razon_social__icontains=data['prov_input'], empresa=empresa_actual).first()
                        
                        if not proveedor:
                            errores.append(f"Ref {ref}: No se encontró el proveedor '{data['prov_input']}'.")
                            continue

                        # Buscar Almacén
                        almacen = None
                        if data['alm_input']:
                            if data['alm_input'].isdigit():
                                almacen = Almacen.objects.filter(id=int(data['alm_input']), empresa=empresa_actual).first()
                            if not almacen:
                                almacen = Almacen.objects.filter(nombre__icontains=data['alm_input'], empresa=empresa_actual).first()

                        # Buscar Moneda
                        moneda = None
                        if data['moneda_input']:
                            moneda = Moneda.objects.filter(siglas__iexact=data['moneda_input'], empresa=empresa_actual).first()

                        # Crear Orden de Compra
                        orden = OrdenCompra.objects.create(
                            empresa=empresa_actual,
                            proveedor=proveedor,
                            usuario=request.user,
                            sucursal_empresa=sucursal_obj,
                            almacen_destino=almacen,
                            moneda=moneda,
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
                                DetalleCompra.objects.create(
                                    orden_compra=orden,
                                    producto=producto,
                                    cantidad=item['cantidad'],
                                    precio_costo=item['costo']
                                )
                        
                        creadas += 1
                    except Exception as e:
                        errores.append(f"Ref {ref}: {str(e)}")
            
            if creadas == 0 and errores:
                return JsonResponse({'success': False, 'error': f"Error: {errores[0]}"})

            msg = f'Importación exitosa. {creadas} órdenes de compra creadas.'
            if errores: msg += f' ({len(errores)} errores)'
            return JsonResponse({'success': True, 'message': msg})

        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)})
            
    return JsonResponse({'success': False, 'error': 'Solicitud inválida.'})

@login_required(login_url='/login/')
@require_purchase_permission('ordenes_compra', 'ver')
def exportar_compras_excel(request):
    empresa_actual = get_empresa_actual(request)
    if not empresa_actual:
        return HttpResponse("No autorizado", status=403)

    # --- Filtrado ---
    from django.db.models import Q
    q = request.GET.get('q', '')
    folio_compra = request.GET.get('folio_compra', '')
    folio_solicitud = request.GET.get('folio_solicitud', '')
    proveedor_id = request.GET.get('proveedor_id', '')
    fecha = request.GET.get('fecha', '')
    estado = request.GET.get('estado', '')
    sucursal_id_filtro = request.GET.get('sucursal', '')

    compras = OrdenCompra.objects.filter(empresa=empresa_actual).select_related('proveedor', 'usuario', 'sucursal_empresa').order_by('-fecha', '-id')

    if q:
        compras = compras.filter(
            Q(id__icontains=q) | Q(proveedor__razon_social__icontains=q) |
            Q(usuario__username__icontains=q) | Q(estado__icontains=q)
        )
    if folio_compra:
        clean_folio = folio_compra.upper().replace('OC-', '').replace('OC', '').strip()
        compras = compras.filter(id__icontains=clean_folio)
    if folio_solicitud:
        clean_sol = folio_solicitud.upper().replace('SOL-', '').replace('SOL', '').strip()
        compras = compras.filter(solicitud_origen__id__icontains=clean_sol)
    if proveedor_id and proveedor_id != 'all':
        compras = compras.filter(proveedor_id=proveedor_id)
    if fecha:
        try: compras = compras.filter(fecha__date=fecha)
        except: pass
    if estado:
        compras = compras.filter(estado=estado)
    if sucursal_id_filtro:
        compras = compras.filter(sucursal_empresa_id=sucursal_id_filtro)

    # --- Generar Excel ---
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Reporte de Compras"

    headers = [
        'ID', 'Folio', 'Proveedor', 'Vendedor', 'Sucursal', 'Solicitud Origen', 
        'Fecha', 'Estado', 'Total', 'Saldo Pendiente'
    ]
    ws.append(headers)

    for c in compras:
        ws.append([
            c.id, f"OC-{c.id:04d}", c.proveedor.razon_social, c.usuario.get_full_name() or c.usuario.username,
            c.sucursal_empresa.nombre if c.sucursal_empresa else "Principal",
            c.solicitud_origen_id or "N/A",
            c.fecha.strftime('%Y-%m-%d %H:%M'),
            c.get_estado_display(),
            c.total,
            c.saldo_pendiente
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
    response['Content-Disposition'] = f'attachment; filename="Reporte_Compras_{empresa_actual.nombre}.xlsx"'
    wb.save(response)
    return response

from django.db.models import Q

@login_required(login_url='/login/')
@require_purchase_permission('ordenes_compra', 'ver')
def dashboard_compras(request):
    empresa_actual = get_empresa_actual(request)
    if not empresa_actual:
        return render(request, 'error_sin_empresa.html', status=403)

    # --- LÓGICA DE FILTRADO ---
    q = request.GET.get('q', '')
    folio_compra = request.GET.get('folio_compra', '')
    folio_solicitud = request.GET.get('folio_solicitud', '')
    proveedor_id = request.GET.get('proveedor_id', '')
    fecha = request.GET.get('fecha', '')
    estado = request.GET.get('estado', '')
    sucursal_id_filtro = request.GET.get('sucursal', '')

    compras_list = OrdenCompra.objects.filter(empresa=empresa_actual).select_related('proveedor', 'usuario', 'sucursal_empresa').order_by('-fecha', '-id')

    if q:
        compras_list = compras_list.filter(
            Q(id__icontains=q) |
            Q(solicitud_origen__id__icontains=q) |
            Q(proveedor__razon_social__icontains=q) |
            Q(usuario__username__icontains=q) |
            Q(notas__icontains=q) |
            Q(estado__icontains=q)
        )
    if folio_compra:
        # Limpiar el folio por si el usuario escribe "OC-0001" o "OC0001"
        clean_folio = folio_compra.upper().replace('OC-', '').replace('OC', '').strip()
        compras_list = compras_list.filter(id__icontains=clean_folio)
    if folio_solicitud:
        # Limpiar el folio por si el usuario escribe "SOL-0001" o "SOL0001"
        clean_solicitud = folio_solicitud.upper().replace('SOL-', '').replace('SOL', '').strip()
        compras_list = compras_list.filter(solicitud_origen__id__icontains=clean_solicitud)
    if proveedor_id and proveedor_id != 'all':
        compras_list = compras_list.filter(proveedor_id=proveedor_id)
    if fecha:
        try:
            compras_list = compras_list.filter(fecha__date=fecha)
        except:
            pass
    if estado:
        compras_list = compras_list.filter(estado=estado)
    if sucursal_id_filtro:
        compras_list = compras_list.filter(sucursal_empresa_id=sucursal_id_filtro)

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
        'folio_compra': folio_compra,
        'folio_solicitud': folio_solicitud,
        'proveedor_id': proveedor_id,
        'proveedor_nombre': proveedor_nombre_display,
        'fecha': fecha,
        'estado': estado,
        'sucursal': sucursal_id_filtro
    }
    # --- FIN LÓGICA DE FILTRADO ---
    from preferencias.models import Sucursal
    sucursales_lista = Sucursal.objects.filter(empresa=empresa_actual).order_by('nombre')

    paginator = Paginator(compras_list, 20)
    page_number = request.GET.get('page')
    page_obj = paginator.get_page(page_number)

    productos = Producto.objects.filter(empresa=empresa_actual).prefetch_related('barcodes')
    almacenes = Almacen.objects.filter(empresa=empresa_actual)
    proveedores_activos = Proveedor.objects.filter(empresa=empresa_actual, estado='activo')
    todos_los_proveedores = Proveedor.objects.filter(empresa=empresa_actual)
    monedas = Moneda.objects.filter(empresa=empresa_actual)

    # --- DATOS PARA EL MODAL DE PAGO ---
    from tesoreria.models import CajaBanco
    cajas_y_bancos = CajaBanco.objects.filter(empresa=empresa_actual, activo=True)

    from categorias.models import ListaPrecioCosto
    listas_costos = ListaPrecioCosto.objects.filter(empresa=empresa_actual, tipo='costo', activo=True)
    centros_costos = CentroCosto.para_usuario(empresa_actual, request.user)

    context = {
        'page_obj': page_obj,
        'productos': productos,
        'almacenes': almacenes,
        'proveedores': proveedores_activos,
        'todos_los_proveedores': todos_los_proveedores,
        'monedas': monedas,
        'listas_costos': listas_costos,
        'cajas_y_bancos': cajas_y_bancos,
        'sucursales': sucursales_lista,
        'centros_costos': centros_costos,
        'section': 'compras',
        'filtros': filtros
    }
    return render(request, 'dashboard_compras.html', context)

@login_required
@require_purchase_permission('ordenes_compra', 'crear', json_response=True)
def crear_compra(request):
    if request.method == 'POST':
        try:
            empresa_actual = get_empresa_actual(request)
            if not empresa_actual:
                 return JsonResponse({'success': False, 'error': 'No se pudo detectar tu empresa.'})

            orden = crear_orden_compra_servicio(
                usuario=request.user,
                data_post=request.POST,
                empresa_actual=empresa_actual,
                session_sucursal_id=request.session.get('sucursal_id')
            )

            crear_notificacion(
                empresa=empresa_actual,
                actor=request.user,
                mensaje=f'creó la orden de compra OC-{orden.id:04d}',
                propietario=request.user
            )

            return JsonResponse({'success': True, 'message': 'Orden creada correctamente.'})
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)})
    return JsonResponse({'success': False, 'error': 'Método no permitido'})

@login_required
def cambiar_estado_compra(request, compra_id):
    if request.method == 'POST':
        nuevo_estado = request.POST.get('estado')
        empresa_actual = get_empresa_actual(request)
        perms = get_granular_purchase_permissions(request).get('ordenes_compra', {})
        if nuevo_estado == 'aprobada' and not perms.get('aprobar'):
            return JsonResponse({'success': False, 'error': 'No tienes permisos para aprobar órdenes de compra.'}, status=403)
        elif nuevo_estado == 'cancelada' and not perms.get('cancelar'):
            return JsonResponse({'success': False, 'error': 'No tienes permisos para cancelar órdenes de compra.'}, status=403)
        elif nuevo_estado not in ['aprobada', 'cancelada'] and not perms.get('editar'):
            return JsonResponse({'success': False, 'error': 'No tienes permisos para editar órdenes de compra.'}, status=403)
        compra = get_object_or_404(OrdenCompra, id=compra_id, empresa=empresa_actual)

        # Validación de Periodo Contable Cerrado
        if nuevo_estado in ['aprobada', 'recibida', 'parcial', 'cancelada']:
            from centros_costos.models import PeriodoContable
            valido_per, err_per = PeriodoContable.validar_fecha_no_cerrada(empresa_actual, compra.fecha)
            if not valido_per:
                return JsonResponse({'success': False, 'error': f'No se puede modificar la orden de compra: {err_per}'}, status=400)

        # Control Activo de Disponibilidad Presupuestal (SAP Availability Control)
        if nuevo_estado in ['aprobada', 'recibida', 'parcial'] and compra.centro_costo:
            monto_oc_mxn = Decimal(str(compra.calcular_total or 0)) * Decimal(str(compra.tipo_cambio or 1))
            val_pres = compra.centro_costo.validar_disponibilidad(monto_nuevo=monto_oc_mxn, exclude_orden_id=compra.id)
            if val_pres.get('bloquea'):
                from preferencias.permissions import is_admin_or_superuser, user_has_centros_costos_permission
                puede_sobregirar = is_admin_or_superuser(request.user) or user_has_centros_costos_permission(request, 'centros_costos', 'autorizar_sobregiro')
                if not puede_sobregirar:
                    return JsonResponse({'success': False, 'error': val_pres.get('mensaje')}, status=400)

        if nuevo_estado in ['borrador', 'aprobada', 'recibida', 'cancelada', 'parcial']:
            compra.estado = nuevo_estado
            compra.save()

            accion_map = {
                'borrador': 'creacion',
                'aprobada': 'aprobacion',
                'cancelada': 'cancelacion',
                'recibida': 'recibida',
                'parcial': 'parcial',
            }
            accion = accion_map.get(nuevo_estado, nuevo_estado)
            HistorialOrdenCompra.objects.create(
                orden_compra=compra,
                usuario=request.user,
                accion=accion,
                comentario=f'Estado cambiado a {compra.get_estado_display()}.'
            )

            crear_notificacion(
                empresa=empresa_actual,
                actor=request.user,
                mensaje=f'cambió estado de OC-{compra.id:04d} a {nuevo_estado}',
                propietario=compra.usuario
            )
            return JsonResponse({'success': True, 'message': f'Estado cambiado a {nuevo_estado}'})
        else:
            return JsonResponse({'success': False, 'error': 'Estado inválido'})
    return JsonResponse({'success': False, 'error': 'Método no permitido'})

@login_required
@require_purchase_permission('ordenes_compra', 'ver', json_response=True)
def obtener_compra_json(request, compra_id):
    try:
        empresa_actual = get_empresa_actual(request)
        orden = get_object_or_404(OrdenCompra, id=compra_id, empresa=empresa_actual)
        detalles = DetalleCompra.objects.filter(orden_compra=orden)

        detalles_list = []
        for d in detalles:
            detalles_list.append({
                'producto_id': d.producto.id,
                'producto_nombre': d.producto.nombre,
                'cantidad': d.cantidad,
                'unidad_compra': d.unidad_compra or '',
                'unidad_compra_display': d.unidad_compra_display,
                'factor_conversion': float(d.factor_conversion or 1.0),
                'cantidad_inventario': float(d.cantidad_inventario_calculada),
                'unidad_base': d.producto.get_unidad_medida_display() or d.producto.unidad_medida,
                'precio': float(d.precio_costo),
                'iva_porcentaje': float(d.producto.iva or 0),
                'subtotal': float(d.subtotal),
                'iva_monto': float(d.iva_monto),
                'total': float(d.total),
            })

        historial_data = [
            {
                'id': h.id,
                'accion': h.accion,
                'accion_display': h.get_accion_display(),
                'usuario': h.usuario.get_full_name() or h.usuario.username if h.usuario else 'Sistema',
                'comentario': h.comentario,
                'fecha': h.fecha.strftime("%d/%m/%Y %H:%M"),
            }
            for h in orden.historial.all()
        ]

        if not historial_data:
            creador = orden.usuario.get_full_name() or orden.usuario.username if orden.usuario else 'Sistema'
            historial_data.append({
                'id': 0,
                'accion': 'creacion',
                'accion_display': 'Creada',
                'usuario': creador,
                'comentario': 'Orden de compra registrada.',
                'fecha': orden.fecha.strftime("%d/%m/%Y %H:%M"),
            })
            if orden.estado in ['aprobada', 'recibida', 'parcial', 'cancelada']:
                display_map = {
                    'aprobada': 'Aprobada',
                    'recibida': 'Recibida',
                    'parcial': 'Recepción Parcial',
                    'cancelada': 'Cancelada',
                }
                historial_data.append({
                    'id': 0,
                    'accion': orden.estado,
                    'accion_display': display_map.get(orden.estado, orden.get_estado_display()),
                    'usuario': creador,
                    'comentario': f'Estado: {orden.get_estado_display()}.',
                    'fecha': orden.fecha.strftime("%d/%m/%Y %H:%M"),
                })

        data = {
            'id': orden.id,
            'folio': f"OC-{orden.id:04d}",
            'proveedor_id': orden.proveedor.id,
            'proveedor_nombre': orden.proveedor.razon_social,
            'sucursal_empresa_id': orden.sucursal_empresa.id if orden.sucursal_empresa else '',
            'sucursal_id': orden.sucursal.id if orden.sucursal else '',
            'sucursal_nombre': orden.sucursal.nombre if orden.sucursal else 'Matriz / Principal',
            'almacen_id': orden.almacen_destino.id if orden.almacen_destino else '',
            'almacen_nombre': orden.almacen_destino.nombre if orden.almacen_destino else 'No asignado',
            'centro_costo_id': orden.centro_costo.id if orden.centro_costo else '',
            'centro_costo_nombre': f"[{orden.centro_costo.codigo}] {orden.centro_costo.nombre}" if orden.centro_costo else '',
            'moneda_id': orden.moneda.id if orden.moneda else '',
            'moneda_nombre': orden.moneda.siglas if orden.moneda else 'MXN',
            'tipo_cambio': str(orden.tipo_cambio),
            'descuento': str(orden.descuento),
            'fecha': orden.fecha.strftime('%Y-%m-%d'),
            'fecha_formateada': orden.fecha.strftime('%d/%m/%Y'),
            'notas': orden.notas or '',
            'estado': orden.estado,
            'estado_display': orden.get_estado_display(),
            'aplica_iva': orden.aplica_iva,
            'detalles': detalles_list,
            'historial': historial_data,
            'subtotal_total': float(orden.calcular_subtotal),
            'iva_total': float(orden.calcular_iva),
            'gran_total': float(orden.calcular_total)
        }
        return JsonResponse(data)
    except Exception as e:
        return JsonResponse({'error': str(e)}, status=400)

@login_required
@require_purchase_permission('ordenes_compra', 'registrar_pago', json_response=True)
def api_info_pago_compra(request, compra_id):
    """Devuelve los datos necesarios para el modal de pago de una compra"""
    empresa_actual = get_empresa_actual(request)
    compra = get_object_or_404(OrdenCompra, id=compra_id, empresa=empresa_actual)

    data = {
        'id': compra.id,
        'proveedor_nombre': compra.proveedor.razon_social,
        'rfc': compra.proveedor.rfc or '--',
        'fecha_compra': compra.fecha.strftime('%d/%m/%Y'),
        'total_compra': float(compra.total),
        'total_pagado': float(compra.total_pagado),
        'saldo_pendiente': float(compra.saldo_pendiente),
        'moneda_id': compra.moneda.id if compra.moneda else None,
        'moneda_siglas': compra.moneda.siglas if compra.moneda else 'MXN',
        'tipo_cambio_oc': float(compra.tipo_cambio),
        'total_compra_mxn': float(compra.total_en_pesos),
        'total_pagado_mxn': float(compra.total_pagado_en_pesos),
        'saldo_pendiente_mxn': float(compra.saldo_pendiente_en_pesos),
    }
    return JsonResponse(data)

@login_required
@require_purchase_permission('ordenes_compra', 'editar', json_response=True)
@transaction.atomic
def actualizar_compra(request, compra_id):
    if request.method == 'POST':
        try:
            empresa_actual = get_empresa_actual(request)
            orden = get_object_or_404(OrdenCompra, id=compra_id, empresa=empresa_actual)

            from proveedores.models import SucursalProveedor
            from preferencias.models import Sucursal

            prov_id = request.POST.get('proveedor')
            prov_obj = get_object_or_404(Proveedor, id=prov_id, empresa=empresa_actual)

            suc_prov_id = request.POST.get('sucursal')
            suc_prov_obj = SucursalProveedor.objects.filter(id=suc_prov_id, proveedor=prov_obj).first() if suc_prov_id else None

            suc_emp_id = request.POST.get('sucursal_empresa')
            suc_emp_obj = Sucursal.objects.filter(id=suc_emp_id, empresa=empresa_actual).first() if suc_emp_id else None

            alm_id = request.POST.get('almacen')
            alm_obj = Almacen.objects.filter(id=alm_id, empresa=empresa_actual).first() if alm_id else None

            mon_id = request.POST.get('moneda')
            mon_obj = Moneda.objects.filter(id=mon_id, empresa=empresa_actual).first() if mon_id else None

            # 1. Actualizar Cabecera
            orden.proveedor = prov_obj
            orden.sucursal = suc_prov_obj
            orden.sucursal_empresa = suc_emp_obj
            orden.almacen_destino = alm_obj
            orden.moneda = mon_obj
            orden.tipo_cambio = request.POST.get('tipo_cambio', '1.0000')
            orden.descuento = request.POST.get('descuento', '0.00')

            cc_id = request.POST.get('centro_costo') or request.POST.get('centro_costo_id')
            if cc_id and str(cc_id).strip().isdigit():
                orden.centro_costo = CentroCosto.objects.filter(id=int(cc_id), empresa=empresa_actual).first()
            else:
                orden.centro_costo = None

            nueva_fecha_str = request.POST.get('fecha')
            if nueva_fecha_str:
                from datetime import datetime
                try:
                    nueva_fecha = datetime.strptime(nueva_fecha_str, '%Y-%m-%d').date()
                    orden.fecha = nueva_fecha
                except ValueError: pass

            orden.notas = request.POST.get('notas')
            orden.aplica_iva = request.POST.get('aplica_iva') == 'on'
            orden.save()

            # 2. Manejo de Ítems
            orden.detalles.all().delete()
            productos_ids = request.POST.getlist('producto_id[]')
            cantidades = request.POST.getlist('cantidad[]')
            precios = request.POST.getlist('precio_unitario[]')
            unidades_compra = request.POST.getlist('unidad_compra[]')
            factores_conv = request.POST.getlist('factor_conversion[]')
            cantidades_inv = request.POST.getlist('cantidad_inventario[]')

            for i in range(len(productos_ids)):
                prod_id = productos_ids[i]
                if not prod_id: continue
                cant = int(cantidades[i])
                precio = float(precios[i])
                u_compra = unidades_compra[i] if i < len(unidades_compra) else ''

                try:
                    f_conv = Decimal(str(factores_conv[i])) if i < len(factores_conv) and factores_conv[i] else Decimal('1.0000')
                except Exception:
                    f_conv = Decimal('1.0000')

                try:
                    c_inv = Decimal(str(cantidades_inv[i])) if i < len(cantidades_inv) and cantidades_inv[i] else (Decimal(str(cant)) * f_conv)
                except Exception:
                    c_inv = Decimal(str(cant)) * f_conv

                if prod_id and cant > 0:
                    prod_obj = Producto.objects.filter(id=prod_id, empresa=empresa_actual).first()
                    if not prod_obj:
                        continue
                    DetalleCompra.objects.create(
                        orden_compra=orden,
                        producto=prod_obj,
                        cantidad=cant,
                        precio_costo=precio,
                        unidad_compra=u_compra or None,
                        factor_conversion=f_conv,
                        cantidad_inventario=c_inv
                    )

            # Control Activo de Disponibilidad Presupuestal (SAP AVC)
            comentario_edicion = 'Orden de compra modificada.'
            if orden.centro_costo:
                monto_oc_mxn = Decimal(str(orden.calcular_total or 0)) * Decimal(str(orden.tipo_cambio or 1))
                val_pres = orden.centro_costo.validar_disponibilidad(monto_nuevo=monto_oc_mxn, exclude_orden_id=orden.id)
                if val_pres.get('bloquea'):
                    from preferencias.permissions import is_admin_or_superuser, user_has_centros_costos_permission
                    puede_sobregirar = is_admin_or_superuser(request.user) or user_has_centros_costos_permission(request, 'centros_costos', 'autorizar_sobregiro')
                    if not puede_sobregirar:
                        raise ValueError(val_pres.get('mensaje'))
                    else:
                        comentario_edicion = 'Orden modificada con autorización de sobregiro presupuestal.'

            HistorialOrdenCompra.objects.create(
                orden_compra=orden,
                usuario=request.user,
                accion='edicion',
                comentario=comentario_edicion
            )

            return JsonResponse({'success': True, 'message': 'Orden actualizada correctamente.'})
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)})
    return JsonResponse({'success': False, 'error': 'Método no permitido'})

@login_required
@require_purchase_permission('ordenes_compra', 'consolidar', json_response=True)
@transaction.atomic
def consolidar_compras_ajax(request):
    if request.method == 'POST':
        try:
            empresa_actual = get_empresa_actual(request)
            if not empresa_actual:
                return JsonResponse({'success': False, 'message': 'Empresa no detectada.'})

            # 1. Obtener órdenes en borrador
            sucursal_id_req = request.GET.get('sucursal')
            session_sucursal_id = request.session.get('sucursal_id')
            
            ordenes_borrador = OrdenCompra.objects.filter(
                empresa=empresa_actual,
                estado='borrador'
            ).select_related('proveedor', 'sucursal', 'moneda', 'almacen_destino', 'sucursal_empresa')

            if sucursal_id_req:
                ordenes_borrador = ordenes_borrador.filter(sucursal_empresa_id=sucursal_id_req)

            if not ordenes_borrador.exists():
                return JsonResponse({'success': False, 'message': 'No hay órdenes en borrador para consolidar.'})

            # 2. Agrupar por (Proveedor, Sucursal Prov, Moneda, Almacén, Sucursal Empresa)
            grupos = {}
            for oc in ordenes_borrador:
                llave = (
                    oc.proveedor_id,
                    oc.sucursal_id,
                    oc.moneda_id,
                    oc.almacen_destino_id,
                    oc.sucursal_empresa_id
                )
                if llave not in grupos:
                    grupos[llave] = []
                grupos[llave].append(oc)

            ordenes_creadas_count = 0

            # 3. Procesar cada grupo
            for llave, lista_ocs in grupos.items():
                if len(lista_ocs) < 2:
                    continue

                # Datos base de la nueva OC
                oc_base = lista_ocs[0]

                # Folios a consolidar
                folios = [f"OC-{oc.id:04d}" for oc in lista_ocs]
                leyenda_notas = f"Orden de compra creada de los folios {', '.join(folios)}"

                # Determinar sucursal empresa
                # Prioridad: 1. Sucursal de las originales, 2. Filtro, 3. Sesión
                final_sucursal_empresa_id = llave[4]
                if not final_sucursal_empresa_id:
                    # Si no hay sucursal en el grupo (Principal), intentamos asignar la seleccionada
                    final_sucursal_empresa_id = sucursal_id_req or session_sucursal_id

                # Crear la nueva OC
                nueva_oc = OrdenCompra.objects.create(
                    proveedor_id=llave[0],
                    sucursal_id=llave[1],
                    moneda_id=llave[2],
                    almacen_destino_id=llave[3],
                    sucursal_empresa_id=final_sucursal_empresa_id,
                    tipo_cambio=oc_base.tipo_cambio,
                    fecha=timezone.now(),
                    estado='borrador',
                    empresa=empresa_actual,
                    usuario=request.user,
                    notas=leyenda_notas,
                    aplica_iva=oc_base.aplica_iva
                )

                # Mover detalles
                for oc_original in lista_ocs:
                    for det in oc_original.detalles.all():
                        DetalleCompra.objects.create(
                            orden_compra=nueva_oc,
                            producto=det.producto,
                            cantidad=det.cantidad,
                            precio_costo=det.precio_costo or 0,
                            detalle_pedido_origen=det.detalle_pedido_origen
                        )

                    # Cancelar la original
                    oc_original.estado = 'cancelada'
                    oc_original.notas = f"{oc_original.notas or ''} [CONSOLIDADA EN OC-{nueva_oc.id:04d}]".strip()
                    oc_original.save()

                ordenes_creadas_count += 1

            if ordenes_creadas_count > 0:
                return JsonResponse({'success': True, 'message': f'Consolidación exitosa. Se generaron {ordenes_creadas_count} nuevas órdenes unificadas.'})
            else:
                return JsonResponse({'success': False, 'message': 'No se encontraron órdenes que pudieran ser agrupadas (mismo proveedor, sucursal, moneda y almacén).'})

        except Exception as e:
            return JsonResponse({'success': False, 'message': f'Error: {str(e)}'})

    return JsonResponse({'success': False, 'message': 'Método no permitido.'})

@login_required
@require_purchase_permission('ordenes_compra', 'imprimir')
def imprimir_compra(request, pk):
    """Genera la vista para impresión de orden de compra (PDF)"""
    empresa_actual = get_empresa_actual(request)
    orden = get_object_or_404(OrdenCompra, id=pk, empresa=empresa_actual)

    # Limpiar nombre del usuario
    usuario_nombre = orden.usuario.get_full_name()
    if not usuario_nombre:
        usuario_nombre = orden.usuario.username.split('@')[0]

    context = {
        'orden': orden,
        'empresa': empresa_actual,
        'usuario_nombre': usuario_nombre,
    }
    return render(request, 'compras/imprimir_compra.html', context)
