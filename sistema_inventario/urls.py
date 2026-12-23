from django.contrib import admin
from django.urls import path, include

# --- TUS IMPORTS EXISTENTES ---
from core.views import (
    dashboard_inventario, crear_producto_ajax, obtener_producto_json, actualizar_producto_ajax,
    api_detalle_producto_inventario,
    api_detalle_documento,
    actualizar_precio_producto,
    obtener_modificadores_json,
    guardar_modificador_ajax,
    eliminar_modificador_ajax,
    api_listar_conversiones,
    api_guardar_conversion,
    api_eliminar_conversion
)
# NOTA: Eliminamos 'dashboard_compras' de aquí porque ahora vive en la app 'compras'
from ventas.views import dashboard_ventas     
from cotizaciones.views import (
    dashboard_cotizaciones, crear_cotizacion, 
    obtener_cotizacion_json, actualizar_cotizacion, 
    aprobar_cotizacion, recotizar, cancelar_cotizacion,
    imprimir_cotizacion
)
from clientes.views import (
    dashboard_clientes, crear_cliente, obtener_cliente_json, actualizar_cliente, 
    obtener_contactos_cliente, guardar_contactos_cliente,
    descargar_plantilla_clientes, importar_clientes_ajax, exportar_clientes_excel,
    api_creditos_cliente
)
from preferencias.views import (
    dashboard_preferencias, crear_usuario_ajax, crear_moneda_ajax,
    api_detalle_usuario, actualizar_usuario_ajax, api_probar_smtp,
    api_detalle_moneda, actualizar_moneda_ajax,
    exportar_datos_zip, exportar_datos_sql, reiniciar_transacciones_ajax, reiniciar_catalogos_ajax,
    crear_rol_ajax, api_detalle_rol, actualizar_rol_ajax,
    crear_sucursal_ajax, api_detalle_sucursal, actualizar_sucursal_ajax, eliminar_sucursal_ajax,
    cambiar_sucursal_ajax, actualizar_obligaciones_patronales_ajax,
    guardar_doc_requerido_empleado_ajax, eliminar_doc_requerido_empleado_ajax, cargar_docs_sugeridos_empleado_ajax,
    guardar_configuracion_jornada_ajax,
    obtener_sucursales_usuario_json, guardar_sucursales_usuario_ajax,
    actualizar_config_ecommerce_ajax,
    api_verificar_bot_telegram, api_detectar_chats_telegram, api_probar_telegram_usuario
)
from pedidos.views import portal_ecommerce, crear_pedido_ecommerce_ajax, ticket_pedido_ecommerce
from django.contrib.auth import views as auth_views 
from django.contrib.auth import logout
from django.shortcuts import render, redirect

# --- IMPORT DE PROVEEDORES ---
from proveedores.views import (
    dashboard_proveedores, crear_proveedor, 
    obtener_proveedor_json, actualizar_proveedor, 
    desactivar_proveedor,
    descargar_plantilla_proveedores, importar_proveedores_ajax, exportar_proveedores_excel
)

from solicitudcompras import views as sc_views

def vista_salir(request):
    logout(request)
    return redirect('login')

from django.views.generic import TemplateView

def redirect_after_login(request):
    if request.user.username == 'madmin@crossoversuite':
        return redirect('dashboard_panel')
    if hasattr(request.user, 'beneficiario'):
        return redirect('portal_beneficiarios')
    if hasattr(request.user, 'proveedor_rh'):
        return redirect('portal_proveedores')
    if hasattr(request.user, 'empleado'):
        return redirect('portal_asistencias_empleado')
    return redirect('dashboard_inicio')

def index_view(request):
    if request.user.is_authenticated:
        return redirect_after_login(request)
    return render(request, 'landing.html')

urlpatterns = [
    path('', index_view, name='landing'),
    path('inicio/', include('inicio.urls')),
    path('login-redirect/', redirect_after_login, name='login_redirect'),
    path('panel/', include('panel.urls')),
    
    path('preferencias/crear-usuario/', crear_usuario_ajax, name='crear_usuario_ajax'),
    path('preferencias/api/usuario/<int:user_id>/', api_detalle_usuario, name='api_detalle_usuario'),
    path('preferencias/actualizar-usuario/<int:user_id>/', actualizar_usuario_ajax, name='actualizar_usuario_ajax'),
    path('preferencias/probar-smtp/', api_probar_smtp, name='api_probar_smtp'),
    path('preferencias/api/usuario/<int:user_id>/sucursales/', obtener_sucursales_usuario_json, name='obtener_sucursales_usuario_json'),
    path('preferencias/actualizar-usuario/<int:user_id>/sucursales/', guardar_sucursales_usuario_ajax, name='guardar_sucursales_usuario_ajax'),
    path('preferencias/crear-moneda/', crear_moneda_ajax, name='crear_moneda_ajax'),
    path('preferencias/api/moneda/<int:moneda_id>/', api_detalle_moneda, name='api_detalle_moneda'),
    path('preferencias/actualizar-moneda/<int:moneda_id>/', actualizar_moneda_ajax, name='actualizar_moneda_ajax'),
    path('preferencias/crear-rol/', crear_rol_ajax, name='crear_rol_ajax'),
    path('preferencias/api/rol/<int:rol_id>/', api_detalle_rol, name='api_detalle_rol'),
    path('preferencias/actualizar-rol/<int:rol_id>/', actualizar_rol_ajax, name='actualizar_rol_ajax'),
    
    path('preferencias/crear-sucursal/', crear_sucursal_ajax, name='crear_sucursal_ajax'),
    path('preferencias/api/sucursal/<int:sucursal_id>/', api_detalle_sucursal, name='api_detalle_sucursal'),
    path('preferencias/actualizar-sucursal/<int:sucursal_id>/', actualizar_sucursal_ajax, name='actualizar_sucursal_ajax'),
    path('preferencias/eliminar-sucursal/<int:sucursal_id>/', eliminar_sucursal_ajax, name='eliminar_sucursal_ajax'),
    path('preferencias/cambiar-sucursal/', cambiar_sucursal_ajax, name='cambiar_sucursal_ajax'),
    path('preferencias/actualizar-obligaciones-patronales/', actualizar_obligaciones_patronales_ajax, name='actualizar_obligaciones_patronales_ajax'),
    path('preferencias/documentos-empleados/guardar/', guardar_doc_requerido_empleado_ajax, name='guardar_doc_requerido_empleado_ajax'),
    path('preferencias/documentos-empleados/eliminar/<int:doc_id>/', eliminar_doc_requerido_empleado_ajax, name='eliminar_doc_requerido_empleado_ajax'),
    path('preferencias/documentos-empleados/cargar-sugeridos/', cargar_docs_sugeridos_empleado_ajax, name='cargar_docs_sugeridos_empleado_ajax'),
    path('preferencias/obligaciones-patronales/jornada/guardar/', guardar_configuracion_jornada_ajax, name='guardar_configuracion_jornada_ajax'),
    path('preferencias/actualizar-config-ecommerce/', actualizar_config_ecommerce_ajax, name='actualizar_config_ecommerce_ajax'),
    path('preferencias/telegram/verificar-bot/', api_verificar_bot_telegram, name='api_verificar_bot_telegram'),
    path('preferencias/telegram/detectar-chats/', api_detectar_chats_telegram, name='api_detectar_chats_telegram'),
    path('preferencias/telegram/probar/', api_probar_telegram_usuario, name='api_probar_telegram_usuario'),
    
    # --- RUTAS PÚBLICAS PORTAL ECOMMERCE / PEDIDOS ---
    path('ecommerce/<slug:slug_empresa>/', portal_ecommerce, name='portal_ecommerce'),
    path('ecommerce/<slug:slug_empresa>/crear-pedido/', crear_pedido_ecommerce_ajax, name='crear_pedido_ecommerce_ajax'),
    path('ecommerce/<slug:slug_empresa>/ticket/<int:pedido_id>/', ticket_pedido_ecommerce, name='ticket_pedido_ecommerce'),
    
    # --- RUTAS DE GESTIÓN DE DATOS ---
    path('preferencias/exportar-datos/', exportar_datos_zip, name='exportar_datos_zip'),
    path('preferencias/exportar-datos-sql/', exportar_datos_sql, name='exportar_datos_sql'),
    path('preferencias/reiniciar-transacciones/', reiniciar_transacciones_ajax, name='reiniciar_transacciones_ajax'),
    path('preferencias/reiniciar-catalogos/', reiniciar_catalogos_ajax, name='reiniciar_catalogos_ajax'),
    
    path('admin/', admin.site.urls),
    path('login/', auth_views.LoginView.as_view(template_name='registration/login.html'), name='login'),
    path('logout/', vista_salir, name='logout'),
    
    # --- RUTAS PRINCIPALES DE MÓDULOS ---
    path('inventario/', dashboard_inventario, name='dash_inventario'),
    path('ventas/', include('ventas.urls')),
    
    # --- CORRECCIÓN COMPRAS ---
    # Ahora apunta directamente al archivo urls.py de la app compras
    path('compras/', include('compras.urls')),
    path('pedidos/', include('pedidos.urls')),    
    path('preferencias/', dashboard_preferencias, name='dashboard_preferencias'),
    
    # --- RUTAS DE COTIZACIONES ---
    path('cotizaciones/', include('cotizaciones.urls')),

    # --- RUTAS DE CLIENTES ---
    path('clientes/', dashboard_clientes, name='dashboard_clientes'),
    path('clientes/crear/', crear_cliente, name='crear_cliente'),
    path('api/clientes/<int:cliente_id>/', obtener_cliente_json, name='obtener_cliente'),
    path('clientes/actualizar/<int:cliente_id>/', actualizar_cliente, name='actualizar_cliente'),
    path('api/clientes/<int:cliente_id>/contactos/', obtener_contactos_cliente, name='obtener_contactos'),
    path('api/clientes/guardar/<int:cliente_id>/', guardar_contactos_cliente, name='guardar_contactos'),
    path('api/clientes/<int:cliente_id>/creditos/', api_creditos_cliente, name='api_creditos_cliente'),
    path('clientes/plantilla/', descargar_plantilla_clientes, name='descargar_plantilla_clientes'),
    path('clientes/importar/', importar_clientes_ajax, name='importar_clientes_ajax'),
    path('clientes/exportar/', exportar_clientes_excel, name='exportar_clientes_excel'),

    # --- RUTAS DE PROVEEDORES ---
    path('proveedores/', dashboard_proveedores, name='dashboard_proveedores'),
    path('proveedores/crear/', crear_proveedor, name='crear_proveedor'),
    path('api/proveedores/<int:proveedor_id>/', obtener_proveedor_json, name='obtener_proveedor'),
    path('proveedores/actualizar/<int:proveedor_id>/', actualizar_proveedor, name='actualizar_proveedor'),
    path('proveedores/desactivar/<int:proveedor_id>/', desactivar_proveedor, name='desactivar_proveedor'),
    path('proveedores/plantilla/', descargar_plantilla_proveedores, name='descargar_plantilla_proveedores'),
    path('proveedores/importar/', importar_proveedores_ajax, name='importar_proveedores_ajax'),
    path('proveedores/exportar/', exportar_proveedores_excel, name='exportar_proveedores_excel'),

    # --- CORE Y OTROS INCLUDES ---
    # (Se eliminaron rutas duplicadas que ya vienen en core.urls)
    path('vender/', include('core.urls')),
    path('inventario/', include('core.urls')),
    path('actividades/', include('actividades.urls')),
    
    path('recepciones/', include('recepciones.urls')),
    path('solicitudes-compras/', include('solicitudcompras.urls')),
    path('tesoreria/', include('tesoreria.urls')),
    path('produccion/', include('produccion.urls')),
    path('recursos-humanos/', include('recursos_humanos.urls')),
    path('costeos/', include('costeos.urls')),
    path('centros-costos/', include('centros_costos.urls')),
    path('notificaciones/', include('notificaciones.urls')),
    
    path('inventario/', include('almacenes.urls')), 
    path('inventario/', include('categorias.urls')),
    
    # --- MODIFICADORES ---
    path('inventario/modificadores/<int:producto_id>/', obtener_modificadores_json, name='obtener_modificadores_json'),
    path('inventario/modificadores/guardar/', guardar_modificador_ajax, name='guardar_modificador_ajax'),
    path('inventario/modificadores/eliminar/<int:modificador_id>/', eliminar_modificador_ajax, name='eliminar_modificador_ajax'),

    # --- CONVERSIONES DE UNIDAD (PRESENTACIONES MÚLTIPLES) ---
    path('inventario/conversiones/<int:producto_id>/', api_listar_conversiones, name='api_listar_conversiones_direct'),
    path('inventario/conversiones/guardar/', api_guardar_conversion, name='api_guardar_conversion_direct'),
    path('inventario/conversiones/eliminar/<int:conversion_id>/', api_eliminar_conversion, name='api_eliminar_conversion_direct'),
    path('api/conversiones/<int:producto_id>/', api_listar_conversiones, name='api_listar_conversiones_root'),
    path('api/conversiones/guardar/', api_guardar_conversion, name='api_guardar_conversion_root'),
    path('api/conversiones/eliminar/<int:conversion_id>/', api_eliminar_conversion, name='api_eliminar_conversion_root'),
]

# Servir archivos media (desarrollo y producción)
from django.conf import settings
from django.urls import re_path
from django.views.static import serve

urlpatterns += [
    re_path(r'^media/(?P<path>.*)$', serve, {'document_root': settings.MEDIA_ROOT}),
]

from recursos_humanos.views.attendance import service_worker_checador
urlpatterns += [
    path('sw-checador.js', service_worker_checador, name='service_worker_checador'),
]
