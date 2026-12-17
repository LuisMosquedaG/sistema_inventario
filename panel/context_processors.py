from .models import Empresa
from preferencias.models import Sucursal, AsignacionSucursalUsuario

def empresa_actual(request):
    """
    Context processor para inyectar la empresa actual y sus sucursales en todos los templates.
    """
    if not hasattr(request, 'user') or not request.user.is_authenticated:
        return {}
    
    username = request.user.username
    if '@' in username:
        subdominio = username.split('@')[1]
        try:
            if getattr(request, '_cached_empresa_loaded', False):
                empresa = getattr(request, '_cached_empresa', None)
                if empresa is None:
                    return {}
            else:
                empresa = Empresa.objects.get(subdominio=subdominio)
                request._cached_empresa = empresa
                request._cached_empresa_loaded = True

            asignadas = list(
                AsignacionSucursalUsuario.objects.filter(usuario=request.user)
                .values('sucursal_id', 'es_predeterminada')
            )
            default_sucursal_id = None
            if asignadas:
                sucursales_ids = [a['sucursal_id'] for a in asignadas]
                sucursales = list(
                    Sucursal.objects.filter(empresa=empresa, id__in=sucursales_ids).order_by('nombre')
                )
                pred = next((a['sucursal_id'] for a in asignadas if a['es_predeterminada']), None)
                if pred and pred in sucursales_ids:
                    default_sucursal_id = pred
                else:
                    default_sucursal_id = sucursales_ids[0]
            else:
                sucursales = list(Sucursal.objects.filter(empresa=empresa).order_by('nombre'))
                if sucursales:
                    default_sucursal_id = sucursales[0].id

            # Obtener sucursal seleccionada de la sesión
            sucursal_id = request.session.get('sucursal_id')
            sucursal_actual = None
            valid_ids = {s.id for s in sucursales}

            if sucursal_id is not None:
                try:
                    suc_id_int = int(sucursal_id)
                except (TypeError, ValueError):
                    suc_id_int = None
                if suc_id_int in valid_ids:
                    sucursal_actual = suc_id_int

            if sucursal_actual is None and default_sucursal_id:
                sucursal_actual = default_sucursal_id
                request.session['sucursal_id'] = sucursal_actual

            comunicados_pendientes_count = 0
            emp_user = getattr(request.user, 'empleado', None)
            if emp_user:
                try:
                    from recursos_humanos.models import SolicitudCambioAsistencia, AusenciaEmpleado
                    comunicados_pendientes_count = (
                        SolicitudCambioAsistencia.objects.filter(
                            empleado=emp_user,
                            estado='pendiente'
                        ).count()
                        + AusenciaEmpleado.objects.filter(
                            empresa=empresa,
                            empleado__supervisor_empleado=emp_user,
                            estado='pendiente_jefe'
                        ).count()
                    )
                except Exception:
                    comunicados_pendientes_count = 0

            return {
                'empresa': empresa,
                'sucursales_list': sucursales,
                'sucursal_actual_id': sucursal_actual,
                'comunicados_pendientes_count': comunicados_pendientes_count,
            }
        except Empresa.DoesNotExist:
            return {}
    return {}
