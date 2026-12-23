import threading
from django.contrib.auth.signals import user_logged_in, user_logged_out
from django.db.models.signals import post_delete, post_save

_audit_state = threading.local()

_EXCLUDED_APP_LABELS = {'sessions', 'contenttypes', 'admin', 'migrations', 'notificaciones'}
_EXCLUDED_MODELS = {
    ('preferencias', 'LogAccion'),
    ('auth', 'Permission'),
    ('panel', 'Empresa'),
}

_MODULO_LABELS = {
    'ventas': 'Ventas',
    'pedidos': 'Pedidos',
    'cotizaciones': 'Cotizaciones',
    'compras': 'Compras',
    'solicitudcompras': 'Solicitudes de Compra',
    'recepciones': 'Recepciones',
    'produccion': 'Producción',
    'almacenes': 'Almacenes',
    'core': 'Productos',
    'categorias': 'Catálogos',
    'clientes': 'Clientes',
    'proveedores': 'Proveedores',
    'tesoreria': 'Tesorería',
    'costeos': 'Costeos',
    'centros_costos': 'Centros de Costos',
    'recursos_humanos': 'Obligaciones Patronales',
    'preferencias': 'Configuración',
    'actividades': 'Actividades',
    'panel': 'Sistema',
    'auth': 'Usuarios',
}


def set_audit_context(user=None, empresa=None, ip_address=None):
    _audit_state.user = user
    _audit_state.empresa = empresa
    _audit_state.ip_address = ip_address


def clear_audit_context():
    _audit_state.user = None
    _audit_state.empresa = None
    _audit_state.ip_address = None


def get_client_ip(request):
    if not request:
        return None
    xff = request.META.get('HTTP_X_FORWARDED_FOR')
    if xff:
        return xff.split(',')[0].strip()
    return request.META.get('REMOTE_ADDR')


def _resolver_empresa_usuario(user, request=None):
    if request is not None:
        try:
            from panel.context_processors import empresa_actual as ctx_empresa
            emp = ctx_empresa(request).get('empresa_actual')
            if emp:
                return emp
        except Exception:
            pass
    if user and getattr(user, 'is_authenticated', False):
        try:
            from preferencias.models import AsignacionRolUsuario, AsignacionSucursalUsuario
            asig_rol = AsignacionRolUsuario.objects.select_related('rol__empresa').filter(usuario=user).first()
            if asig_rol and asig_rol.rol and asig_rol.rol.empresa:
                return asig_rol.rol.empresa
            asig_suc = AsignacionSucursalUsuario.objects.select_related('sucursal__empresa').filter(usuario=user).first()
            if asig_suc and asig_suc.sucursal and asig_suc.sucursal.empresa:
                return asig_suc.sucursal.empresa
            username = getattr(user, 'username', '') or ''
            if '@' in username:
                sub = username.split('@', 1)[1].strip()
                if sub:
                    from panel.models import Empresa
                    emp = Empresa.objects.filter(subdominio__iexact=sub).first()
                    if emp:
                        return emp
        except Exception:
            pass
    return None


def registrar_log_accion(empresa=None, usuario=None, accion='', modulo='', documento='', ip_address=None):
    if getattr(_audit_state, 'saving', False):
        return
    try:
        _audit_state.saving = True
        from .models import LogAccion

        usuario_nombre = ''
        user_obj = usuario if (usuario and getattr(usuario, 'is_authenticated', False)) else None
        if user_obj:
            full = (user_obj.get_full_name() or '').strip()
            usuario_nombre = f"{full} ({user_obj.username})" if full else user_obj.username
        elif usuario:
            usuario_nombre = str(usuario)

        LogAccion.objects.create(
            empresa=empresa,
            usuario=user_obj,
            usuario_nombre=usuario_nombre[:150],
            accion=(accion or 'Acción')[:40],
            modulo=(modulo or 'Sistema')[:80],
            documento=(documento or '')[:255],
            ip_address=ip_address,
        )
    except Exception:
        pass
    finally:
        _audit_state.saving = False


def _on_user_logged_in(sender, request, user, **kwargs):
    emp = _resolver_empresa_usuario(user, request=request)
    registrar_log_accion(
        empresa=emp,
        usuario=user,
        accion='Acceso',
        modulo='Sistema',
        documento='Inicio de sesión',
        ip_address=get_client_ip(request),
    )


def _on_user_logged_out(sender, request, user, **kwargs):
    if not user:
        return
    emp = _resolver_empresa_usuario(user, request=request)
    registrar_log_accion(
        empresa=emp,
        usuario=user,
        accion='Cierre de sesión',
        modulo='Sistema',
        documento='Cierre de sesión',
        ip_address=get_client_ip(request),
    )


def _should_audit_model(sender):
    app_label = sender._meta.app_label
    if app_label in _EXCLUDED_APP_LABELS:
        return False
    if (app_label, sender.__name__) in _EXCLUDED_MODELS:
        return False
    return True


def _format_documento(sender, instance):
    verbose = str(getattr(sender._meta, 'verbose_name', sender.__name__)).strip().capitalize()
    try:
        label = str(instance).strip()
    except Exception:
        label = f"ID {getattr(instance, 'pk', '')}"
    return f"{verbose}: {label}"[:255]


def _resolve_instance_empresa(instance):
    emp = getattr(instance, 'empresa', None)
    if emp is not None:
        return emp
    return getattr(_audit_state, 'empresa', None)


def _on_model_post_save(sender, instance, created, **kwargs):
    if getattr(_audit_state, 'saving', False):
        return
    user = getattr(_audit_state, 'user', None)
    if not user or not getattr(user, 'is_authenticated', False):
        return
    if not _should_audit_model(sender):
        return
    update_fields = kwargs.get('update_fields')
    if sender.__name__ == 'User' and update_fields is not None and set(update_fields) <= {'last_login'}:
        return

    registrar_log_accion(
        empresa=_resolve_instance_empresa(instance),
        usuario=user,
        accion='Crear' if created else 'Editar',
        modulo=_MODULO_LABELS.get(sender._meta.app_label, sender._meta.app_label.replace('_', ' ').title()),
        documento=_format_documento(sender, instance),
        ip_address=getattr(_audit_state, 'ip_address', None),
    )


def _on_model_post_delete(sender, instance, **kwargs):
    if getattr(_audit_state, 'saving', False):
        return
    user = getattr(_audit_state, 'user', None)
    if not user or not getattr(user, 'is_authenticated', False):
        return
    if not _should_audit_model(sender):
        return

    registrar_log_accion(
        empresa=_resolve_instance_empresa(instance),
        usuario=user,
        accion='Eliminar',
        modulo=_MODULO_LABELS.get(sender._meta.app_label, sender._meta.app_label.replace('_', ' ').title()),
        documento=_format_documento(sender, instance),
        ip_address=getattr(_audit_state, 'ip_address', None),
    )


def connect_audit_signals():
    user_logged_in.connect(_on_user_logged_in, dispatch_uid='preferencias_audit_login')
    user_logged_out.connect(_on_user_logged_out, dispatch_uid='preferencias_audit_logout')
    post_save.connect(_on_model_post_save, dispatch_uid='preferencias_audit_post_save')
    post_delete.connect(_on_model_post_delete, dispatch_uid='preferencias_audit_post_delete')
