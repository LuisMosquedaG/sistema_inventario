from django.shortcuts import render, get_object_or_404
from django.http import JsonResponse
from django.contrib.auth.decorators import login_required
from .models import Categoria, Subcategoria, ListaPrecioCosto
from panel.models import Empresa  # <--- IMPORTANTE

# --- 1. FUNCIÓN AYUDANTE ESTÁNDAR ---
def get_empresa_actual(request):
    username = request.user.username
    if '@' in username:
        subdominio = username.split('@')[1]
        try:
            return Empresa.objects.get(subdominio=subdominio)
        except Empresa.DoesNotExist:
            return None
    return None

from preferencias.permissions import require_inventory_permission

# --- VISTA PRINCIPAL (LISTADO) ---
@login_required(login_url='/login/')
@require_inventory_permission('categorias', 'ver')
def lista_categorias(request):
    empresa_actual = get_empresa_actual(request)
    
    if not empresa_actual:
        return render(request, 'error_sin_empresa.html', status=403)
    
    # Filtrar por empresa
    categorias = Categoria.objects.filter(empresa=empresa_actual).prefetch_related('subcategorias').order_by('nombre')
    contexto = {
        'categorias': categorias
    }
    return render(request, 'dashboard_categorias.html', contexto)

# --- VISTA LISTAS MAESTRAS ---
@login_required(login_url='/login/')
@require_inventory_permission('listas', 'ver')
def lista_maestra_dashboard(request):
    empresa_actual = get_empresa_actual(request)
    if not empresa_actual:
        return render(request, 'error_sin_empresa.html', status=403)
    
    listas = ListaPrecioCosto.objects.filter(empresa=empresa_actual).order_by('nombre')
    return render(request, 'dashboard_listas.html', {'listas': listas})

# --- API: CREAR LISTA ---
@login_required
@require_inventory_permission('listas', 'crear', json_response=True)
def api_crear_lista(request):
    if request.method == 'POST':
        try:
            empresa_actual = get_empresa_actual(request)
            nombre = request.POST.get('nombre')
            tipo = request.POST.get('tipo')
            porc = request.POST.get('porcentaje_extra', 0)
            monto = request.POST.get('monto_extra', 0)

            dias_semana = request.POST.get('dias_semana', '')
            hora_inicio_str = request.POST.get('hora_inicio')
            hora_fin_str = request.POST.get('hora_fin')

            from datetime import datetime
            hora_inicio = None
            if hora_inicio_str:
                try:
                    hora_inicio = datetime.strptime(hora_inicio_str.strip(), '%H:%M').time()
                except ValueError:
                    pass

            hora_fin = None
            if hora_fin_str:
                try:
                    hora_fin = datetime.strptime(hora_fin_str.strip(), '%H:%M').time()
                except ValueError:
                    pass

            activo_raw = request.POST.get('activo', 'on')
            activo = str(activo_raw).lower() in ('on', 'true', '1', 'si', 'sí')

            ListaPrecioCosto.objects.create(
                nombre=nombre, tipo=tipo,
                porcentaje_extra=porc, monto_extra=monto,
                dias_semana=dias_semana, hora_inicio=hora_inicio, hora_fin=hora_fin,
                activo=activo,
                empresa=empresa_actual
            )
            return JsonResponse({'success': True, 'message': 'Lista creada correctamente.'})
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)})
    return JsonResponse({'success': False, 'error': 'Método no permitido'})

# --- API: DETALLE LISTA ---
@login_required
@require_inventory_permission('listas', 'ver', json_response=True)
def api_detalle_lista(request, id):
    empresa_actual = get_empresa_actual(request)
    lista = get_object_or_404(ListaPrecioCosto, id=id, empresa=empresa_actual)
    return JsonResponse({
        'id': lista.id, 'nombre': lista.nombre, 'tipo': lista.tipo,
        'porcentaje_extra': str(lista.porcentaje_extra),
        'monto_extra': str(lista.monto_extra),
        'dias_semana': lista.dias_semana or '',
        'hora_inicio': lista.hora_inicio.strftime('%H:%M') if lista.hora_inicio else '',
        'hora_fin': lista.hora_fin.strftime('%H:%M') if lista.hora_fin else '',
        'activo': bool(lista.activo)
    })

# --- API: ACTUALIZAR LISTA ---
@login_required
@require_inventory_permission('listas', 'editar', json_response=True)
def api_actualizar_lista(request, id):
    if request.method == 'POST':
        try:
            empresa_actual = get_empresa_actual(request)
            lista = get_object_or_404(ListaPrecioCosto, id=id, empresa=empresa_actual)
            lista.nombre = request.POST.get('nombre')
            lista.tipo = request.POST.get('tipo')
            lista.porcentaje_extra = request.POST.get('porcentaje_extra', 0)
            lista.monto_extra = request.POST.get('monto_extra', 0)

            dias_semana = request.POST.get('dias_semana', '')
            hora_inicio_str = request.POST.get('hora_inicio')
            hora_fin_str = request.POST.get('hora_fin')

            from datetime import datetime
            hora_inicio = None
            if hora_inicio_str:
                try:
                    hora_inicio = datetime.strptime(hora_inicio_str.strip(), '%H:%M').time()
                except ValueError:
                    pass

            hora_fin = None
            if hora_fin_str:
                try:
                    hora_fin = datetime.strptime(hora_fin_str.strip(), '%H:%M').time()
                except ValueError:
                    pass

            lista.dias_semana = dias_semana
            lista.hora_inicio = hora_inicio
            lista.hora_fin = hora_fin
            activo_raw = request.POST.get('activo')
            lista.activo = str(activo_raw).lower() in ('on', 'true', '1', 'si', 'sí') if activo_raw is not None else False
            lista.save()
            return JsonResponse({'success': True, 'message': 'Lista actualizada correctamente.'})
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)})
    return JsonResponse({'success': False, 'error': 'Método no permitido'})

# --- API: CAMBIAR ESTADO (ACTIVO/INACTIVO) DE LISTA ---
@login_required
@require_inventory_permission('listas', 'editar', json_response=True)
def api_toggle_estado_lista(request, id):
    if request.method == 'POST':
        try:
            empresa_actual = get_empresa_actual(request)
            lista = get_object_or_404(ListaPrecioCosto, id=id, empresa=empresa_actual)
            lista.activo = not lista.activo
            lista.save(update_fields=['activo'])
            return JsonResponse({
                'success': True,
                'activo': lista.activo,
                'message': f"Lista {'activada' if lista.activo else 'desactivada'} correctamente."
            })
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)})
    return JsonResponse({'success': False, 'error': 'Método no permitido'})

# --- API: ELIMINAR LISTA ---
@login_required
@require_inventory_permission('listas', 'eliminar', json_response=True)
def api_eliminar_lista(request, id):
    if request.method == 'POST':
        try:
            empresa_actual = get_empresa_actual(request)
            lista = get_object_or_404(ListaPrecioCosto, id=id, empresa=empresa_actual)
            lista.delete()
            return JsonResponse({'success': True, 'message': 'Lista eliminada.'})
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)})
    return JsonResponse({'success': False, 'error': 'Método no permitido'})

# --- API: ACTUALIZACIÓN MASIVA DE COSTO BASE Y PRECIO BASE DE ARTÍCULOS ---
@login_required
@require_inventory_permission('listas', 'editar', json_response=True)
def api_actualizar_precios_masivo(request):
    if request.method != 'POST':
        return JsonResponse({'success': False, 'error': 'Método no permitido'}, status=405)

    try:
        from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
        from django.db import transaction
        from core.models import Producto

        empresa_actual = get_empresa_actual(request)
        if not empresa_actual:
            return JsonResponse({'success': False, 'error': 'Empresa no detectada.'}, status=403)

        tipo = (request.POST.get('tipo') or 'porcentaje').strip().lower()
        if tipo not in ('porcentaje', 'monto'):
            return JsonResponse({'success': False, 'error': 'Tipo de ajuste no válido.'}, status=400)

        costo_raw = (request.POST.get('costo_base') or '').strip()
        precio_raw = (request.POST.get('precio_base') or '').strip()

        if costo_raw == '' and precio_raw == '':
            return JsonResponse({
                'success': False,
                'error': 'Ingresa un valor en Costo Base y/o Precio Base para actualizar.'
            }, status=400)

        delta_costo = None
        delta_precio = None
        try:
            if costo_raw != '':
                delta_costo = Decimal(costo_raw)
            if precio_raw != '':
                delta_precio = Decimal(precio_raw)
        except (InvalidOperation, ValueError):
            return JsonResponse({
                'success': False,
                'error': 'Los valores de Costo Base y Precio Base deben ser numéricos válidos.'
            }, status=400)

        productos = list(Producto.objects.filter(empresa=empresa_actual))
        if not productos:
            return JsonResponse({
                'success': True,
                'actualizados': 0,
                'message': 'No existen artículos registrados para actualizar.'
            })

        campos_actualizar = []
        if delta_costo is not None:
            campos_actualizar.append('precio_costo')
        if delta_precio is not None:
            campos_actualizar.append('precio_venta')

        for p in productos:
            if delta_costo is not None:
                costo_actual = Decimal(str(p.precio_costo or 0))
                if tipo == 'porcentaje':
                    nuevo_costo = costo_actual + (costo_actual * delta_costo / Decimal('100'))
                else:
                    nuevo_costo = costo_actual + delta_costo
                p.precio_costo = max(Decimal('0.00'), nuevo_costo.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP))

            if delta_precio is not None:
                precio_actual = Decimal(str(p.precio_venta or 0))
                if tipo == 'porcentaje':
                    nuevo_precio = precio_actual + (precio_actual * delta_precio / Decimal('100'))
                else:
                    nuevo_precio = precio_actual + delta_precio
                p.precio_venta = max(Decimal('0.00'), nuevo_precio.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP))

        with transaction.atomic():
            Producto.objects.bulk_update(productos, campos_actualizar, batch_size=500)

        return JsonResponse({
            'success': True,
            'actualizados': len(productos),
            'message': f'Se actualizaron {len(productos)} artículo(s) correctamente.'
        })
    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=500)

# --- API: CREAR CATEGORÍA ---
@login_required
@require_inventory_permission('categorias', 'crear', json_response=True)
def api_crear_categoria(request):
    if request.method == 'POST':
        try:
            empresa_actual = get_empresa_actual(request)
            
            if not empresa_actual:
                return JsonResponse({'success': False, 'error': 'Empresa no detectada'})

            data = request.POST
            nombre_cat = data.get('nombre')
            lista_subcats = request.POST.getlist('subcategorias[]') 

            # 1. Crear o recuperar Categoría asignando la empresa
            nueva_categoria, created = Categoria.objects.get_or_create(
                nombre=nombre_cat, 
                empresa=empresa_actual
            )

            # 2. Crear Subcategorías asignando la empresa
            for sub_nombre in lista_subcats:
                if sub_nombre.strip(): 
                    Subcategoria.objects.get_or_create(
                        categoria=nueva_categoria,
                        nombre=sub_nombre.strip(),
                        empresa=empresa_actual  # <--- ASIGNAR EMPRESA A LA SUBCATEGORÍA
                    )

            return JsonResponse({'success': True, 'message': 'Categoría creada/actualizada correctamente.'})
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)})
    return JsonResponse({'success': False, 'error': 'Método no permitido.'})

# --- API: DETALLE CATEGORÍA ---
@login_required
@require_inventory_permission('categorias', 'ver', json_response=True)
def api_detalle_categoria(request, id):
    try:
        empresa_actual = get_empresa_actual(request)
        
        # Seguridad: Verificar que la categoría pertenezca a la empresa
        categoria = get_object_or_404(Categoria, id=id, empresa=empresa_actual)
        
        subcats_data = [{'id': s.id, 'nombre': s.nombre} for s in categoria.subcategorias.all()]
        
        data = {
            'id': categoria.id,
            'nombre': categoria.nombre,
            'subcategorias': subcats_data
        }
        return JsonResponse(data)
    except Exception as e:
        return JsonResponse({'error': 'Categoría no encontrada o acceso denegado'}, status=404)

# --- API: ACTUALIZAR CATEGORÍA ---
@login_required
@require_inventory_permission('categorias', 'editar', json_response=True)
def api_actualizar_categoria(request, id):
    if request.method == 'POST':
        try:
            empresa_actual = get_empresa_actual(request)
            
            # Seguridad: Verificar propiedad
            categoria = get_object_or_404(Categoria, id=id, empresa=empresa_actual)
            
            nombre_anterior = categoria.nombre
            data = request.POST
            nombre_nuevo = data.get('nombre')
            
            categoria.nombre = nombre_nuevo
            categoria.save()
            
            # Si el nombre cambió, actualizar todos los productos correspondientes a la empresa
            if nombre_anterior != nombre_nuevo:
                from core.models import Producto
                Producto.objects.filter(
                    empresa=empresa_actual,
                    categoria=nombre_anterior
                ).update(categoria=nombre_nuevo)
            
            # 1. Borrar subcategorías actuales
            categoria.subcategorias.all().delete()
            
            # 2. Crear las nuevas con la empresa correcta
            lista_subcats = request.POST.getlist('subcategorias[]')
            for sub_nombre in lista_subcats:
                if sub_nombre.strip():
                    Subcategoria.objects.create(
                        categoria=categoria,
                        nombre=sub_nombre.strip(),
                        empresa=empresa_actual
                    )

            return JsonResponse({'success': True, 'message': 'Categoría actualizada correctamente.'})
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)})
    return JsonResponse({'success': False, 'error': 'Método no permitido.'})

# --- API: ELIMINAR CATEGORÍA ---
@login_required
@require_inventory_permission('categorias', 'eliminar', json_response=True)
def api_eliminar_categoria(request, id):
    if request.method == 'POST':
        try:
            empresa_actual = get_empresa_actual(request)
            categoria = get_object_or_404(Categoria, id=id, empresa=empresa_actual)
            
            # Validar si tiene productos asociados antes de eliminar
            from core.models import Producto
            if Producto.objects.filter(categoria=categoria.nombre, empresa=empresa_actual).exists():
                return JsonResponse({'success': False, 'error': 'No se puede eliminar la categoría porque tiene productos asociados.'})
            
            categoria.delete()
            return JsonResponse({'success': True, 'message': 'Categoría eliminada correctamente.'})
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)})
    return JsonResponse({'success': False, 'error': 'Método no permitido.'})

# --- API: OBTENER SUBCATEGORÍAS POR NOMBRE DE CATEGORÍA ---
@login_required
@require_inventory_permission('categorias', 'ver', json_response=True)
def api_subcategorias_por_categoria(request):
    empresa_actual = get_empresa_actual(request)
    nombre_categoria = request.GET.get('categoria_nombre')
    subcategorias = []
    
    try:
        # Seguridad: Buscar categoría que coincida con NOMBRE Y EMPRESA
        # Esto evita confundir "Tecnología" de la Empresa A con "Tecnología" de la Empresa B
        cat = Categoria.objects.get(nombre=nombre_categoria, empresa=empresa_actual)
        subs = cat.subcategorias.all().values('nombre')
        subcategorias = list(subs)
    except Categoria.DoesNotExist:
        pass 

    return JsonResponse(subcategorias, safe=False)