from django.utils import timezone
from .models import Empresa
from datetime import date, timedelta
from django.shortcuts import render, redirect
from django.http import HttpResponseForbidden, JsonResponse

class LicenseAutoRenewalMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.path.startswith(('/static/', '/media/')):
            return self.get_response(request)

        if request.user.is_authenticated:
            username = request.user.username
            if '@' in username:
                subdominio = username.split('@')[1]
                try:
                    empresa = Empresa.objects.get(subdominio=subdominio)
                    request._cached_empresa = empresa
                    request._cached_empresa_loaded = True
                    
                    if empresa.fecha_vencimiento_licencia:
                        today = date.today()
                        
                        # Si ya venció la licencia (hoy es estrictamente mayor al vencimiento)
                        while today > empresa.fecha_vencimiento_licencia:
                            # Avanzar al siguiente periodo automáticamente
                            old_vence = empresa.fecha_vencimiento_licencia
                            empresa.fecha_inicio_licencia = old_vence
                            
                            # Calcular siguiente mes
                            year = old_vence.year
                            month = old_vence.month + 1
                            if month > 12:
                                month = 1
                                year += 1
                            
                            # Manejar el día (si el día es 31 y el siguiente mes tiene 30, etc)
                            # Para simplificar y evitar errores de calendario, usamos el mismo día si es posible
                            day = old_vence.day
                            # Intentamos crear la fecha, si falla bajamos el día hasta que sea válida (ej: 31 de marzo -> 30 de abril)
                            import calendar
                            last_day = calendar.monthrange(year, month)[1]
                            if day > last_day:
                                day = last_day
                                
                            empresa.fecha_vencimiento_licencia = date(year, month, day)
                            empresa.save()
                            
                except Empresa.DoesNotExist:
                    pass
                except Exception:
                    pass

        response = self.get_response(request)
        return response


class TenantStatusMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        # 0. BLOQUEO DE PUNTO DE VENTA (POS)
        if request.user.is_authenticated and request.session.get('pos_bloqueado'):
            pos_allowed_paths = [
                '/ventas/pos/',
                '/ventas/pos/bloquear/',
                '/ventas/pos/desbloquear/',
                '/logout/',
                '/login/',
                '/static/',
                '/media/',
            ]
            if not any(request.path.startswith(p) for p in pos_allowed_paths):
                if request.headers.get('X-Requested-With') == 'XMLHttpRequest' or request.content_type == 'application/json':
                    return JsonResponse({'success': False, 'error': 'El Punto de Venta se encuentra bloqueado. Desbloquéalo primero.'}, status=403)
                return redirect('/ventas/pos/')

        # 1. EXENTAR RUTAS CRÍTICAS (Siempre accesibles)
        exempt_paths = ['/panel/', '/admin/', '/login/', '/logout/', '/static/', '/media/']
        if any(request.path.startswith(path) for path in exempt_paths):
            return self.get_response(request)

        # 1.5 RESTRINGIR USUARIOS DE PORTAL DE EMPLEADO A SU PORTAL DE ASISTENCIAS
        if request.user.is_authenticated and hasattr(request.user, 'empleado') and not request.user.is_superuser and not request.user.is_staff:
            emp_allowed = ['/recursos-humanos/asistencias/portal/', '/notificaciones/api/recientes/', '/sw-checador.js', '/login-redirect/', '/logout/', '/login/', '/static/', '/media/']
            if not any(request.path.startswith(p) for p in emp_allowed):
                if request.headers.get('X-Requested-With') == 'XMLHttpRequest' or request.content_type == 'application/json':
                    return JsonResponse({'success': False, 'error': 'Acceso restringido al portal de asistencias.'}, status=403)
                return redirect('portal_asistencias_empleado')

        if request.user.is_authenticated:
            username = request.user.username.lower()
            
            # 2. BYPASS: Solo el Administrador Maestro o los Súper Admins de cada empresa (sadmin@)
            # Esto cumple la regla: "solo el sadmin tiene acceso normal"
            if username == 'madmin@crossoversuite' or username.startswith('sadmin@'):
                return self.get_response(request)

            if '@' in username:
                parts = username.split('@')
                subdominio = parts[1]
                
                try:
                    if getattr(request, '_cached_empresa_loaded', False):
                        empresa = getattr(request, '_cached_empresa', None)
                        if empresa is None:
                            raise Empresa.DoesNotExist()
                    else:
                        empresa = Empresa.objects.get(subdominio=subdominio)
                        request._cached_empresa = empresa
                        request._cached_empresa_loaded = True
                    
                    # 3. REGLA: INACTIVA (Bloqueo Total)
                    if empresa.estado_servicio == 'inactiva':
                        return render(request, 'error_tenant_status.html', {
                            'empresa': empresa,
                            'mensaje': 'Esta cuenta se encuentra desactivada temporalmente. Favor de contactar a soporte.'
                        }, status=403)

                    # 4. REGLA: SUSPENDIDA (Bloqueo de Escritura)
                    elif empresa.estado_servicio == 'suspendida':
                        # Permitir solo navegación (GET)
                        if request.method != 'GET':
                            # Enviamos siempre la vista HTML. El interceptor global en base.html
                            # se encargará de renderizarla aunque sea una petición AJAX.
                            return render(request, 'error_tenant_status.html', {
                                'empresa': empresa,
                                'mensaje': 'Servicio Suspendido: El sistema se encuentra en modo de consulta (Solo Lectura). No se pueden realizar cambios.'
                            }, status=403)

                except Empresa.DoesNotExist:
                    pass
        
        return self.get_response(request)


class UserDefaultSucursalMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.user.is_authenticated:
            # Evitar madmin, beneficiarios, proveedores y empleados del portal
            if request.user.username != 'madmin@crossoversuite' and not hasattr(request.user, 'beneficiario') and not hasattr(request.user, 'proveedor_rh') and not hasattr(request.user, 'empleado'):
                username = request.user.username
                if '@' in username:
                    subdominio = username.split('@')[1]
                    try:
                        if 'sucursal_id' not in request.session:
                            from panel.models import Empresa
                            from preferencias.models import Sucursal, AsignacionSucursalUsuario
                            
                            if getattr(request, '_cached_empresa_loaded', False):
                                empresa = getattr(request, '_cached_empresa', None)
                                if empresa is None:
                                    raise Empresa.DoesNotExist()
                            else:
                                empresa = Empresa.objects.get(subdominio=subdominio)
                                request._cached_empresa = empresa
                                request._cached_empresa_loaded = True
                            asignadas = AsignacionSucursalUsuario.objects.filter(usuario=request.user)
                            
                            default_sucursal_id = None
                            if asignadas.exists():
                                sucursales_ids = list(asignadas.values_list('sucursal_id', flat=True))
                                # Buscar la predeterminada
                                pred = asignadas.filter(es_predeterminada=True).first()
                                if pred and pred.sucursal_id in sucursales_ids:
                                    default_sucursal_id = pred.sucursal_id
                                else:
                                    default_sucursal_id = sucursales_ids[0]
                            else:
                                sucursales = Sucursal.objects.filter(empresa=empresa).order_by('nombre')
                                if sucursales.exists():
                                    default_sucursal_id = sucursales.first().id
                            
                            if default_sucursal_id:
                                request.session['sucursal_id'] = default_sucursal_id
                    except Exception:
                        pass
        return self.get_response(request)
