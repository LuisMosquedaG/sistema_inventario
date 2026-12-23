from .audit import clear_audit_context, get_client_ip, set_audit_context


class AuditLogMiddleware:
    """Captura el usuario, empresa e IP actuales en thread-local para el Log de Acciones."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, 'user', None)
        empresa = None
        if user and getattr(user, 'is_authenticated', False):
            try:
                from panel.context_processors import empresa_actual as ctx_empresa
                empresa = ctx_empresa(request).get('empresa_actual')
            except Exception:
                empresa = None
        set_audit_context(user=user, empresa=empresa, ip_address=get_client_ip(request))
        try:
            return self.get_response(request)
        finally:
            clear_audit_context()
