from django.apps import AppConfig


class PreferenciasConfig(AppConfig):
    name = 'preferencias'

    def ready(self):
        from .audit import connect_audit_signals
        connect_audit_signals()
