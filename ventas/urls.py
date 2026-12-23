from django.urls import path
from . import views

urlpatterns = [
    # 1. Dashboard Principal de Ventas
    path('', views.dashboard_ventas, name='dashboard_ventas'),

    # 2. Creación de Orden de Venta (directa)
    path('crear-directa/', views.crear_salida_directa, name='crear_salida_directa'),

    # 3. Creación de Orden de Venta (desde un Pedido)
    path('crear-desde-pedido/<int:pedido_id>/', views.crear_orden_venta, name='crear_orden_venta'),
    path('entregar-desde-pedido/<int:pedido_id>/', views.entregar_pedido_directo, name='entregar_pedido_directo'),
    path('api/preparar-entrega-pedido/<int:pedido_id>/', views.api_preparar_entrega_pedido, name='api_preparar_entrega_pedido'),

    # 3. Cambio de Estado simple (Borrador -> Aprobado)
    path('cambiar-estado/<int:ov_id>/<str:nuevo_estado>/', views.cambiar_estado_ov, name='cambiar_estado_ov'),

    # 4. API para preparar el modal de surtido
    path('api/preparar-surtido/<int:ov_id>/', views.api_preparar_surtido, name='api_preparar_surtido'),

    # 5. Ejecución del surtido (POST)
    path('surtir/<int:ov_id>/', views.ejecutar_surtido, name='ejecutar_surtido'),
    
    # 6. Actualización de estado de entrega
    path('actualizar-entrega/<int:ov_id>/', views.actualizar_estado_entrega, name='actualizar_estado_entrega'),

    # 7. Impresión de Orden de Salida
    path('imprimir/<int:pk>/', views.imprimir_salida, name='imprimir_salida'),

    # 8. Importador y Exportador
    path('descargar-plantilla/', views.descargar_plantilla_salidas, name='descargar_plantilla_salidas'),
    path('importar/', views.importar_salidas_ajax, name='importar_salidas_ajax'),
    path('exportar/', views.exportar_salidas_excel, name='exportar_salidas_excel'),

    # 9. Punto de Venta (POS)
    path('pos/', views.punto_de_venta, name='punto_de_venta'),
    path('pos/crear-venta/', views.crear_venta_pos_ajax, name='crear_venta_pos_ajax'),
    path('pos/retiro/', views.registrar_retiro_pos_ajax, name='registrar_retiro_pos_ajax'),
    path('pos/detalle-venta/<int:pedido_id>/', views.detalle_venta_pos_ajax, name='detalle_venta_pos_ajax'),
    path('pos/bloquear/', views.bloquear_pos_ajax, name='bloquear_pos_ajax'),
    path('pos/desbloquear/', views.desbloquear_pos_ajax, name='desbloquear_pos_ajax'),
    path('pos/imprimir-ticket/<int:pedido_id>/', views.imprimir_pedido_ticket, name='imprimir_pedido_ticket'),
    
    # 10. Cortes de Caja
    path('cortes-caja/', views.cortes_caja_list, name='cortes_caja_list'),
    path('cortes-caja/crear-caja/', views.crear_caja_pos_ajax, name='crear_caja_pos_ajax'),
    path('cortes-caja/cambiar-estado/<int:caja_id>/', views.cambiar_estado_caja_pos_ajax, name='cambiar_estado_caja_pos_ajax'),
    path('cortes-caja/eliminar-caja/<int:caja_id>/', views.eliminar_caja_pos_ajax, name='eliminar_caja_pos_ajax'),
    path('cortes-caja/eliminar-corte/<int:registro_id>/', views.eliminar_corte_caja_ajax, name='eliminar_corte_caja_ajax'),
    path('cortes-caja/ventas-sesion/<int:sesion_id>/', views.obtener_ventas_sesion_ajax, name='obtener_ventas_sesion_ajax'),
    path('cortes-caja/articulos-sesion/<int:sesion_id>/', views.obtener_articulos_sesion_ajax, name='obtener_articulos_sesion_ajax'),
    path('pos/apertura-sesion/', views.apertura_sesion_pos_ajax, name='apertura_sesion_pos_ajax'),
    path('pos/totales-sesion/', views.obtener_totales_sesion_ajax, name='obtener_totales_sesion_ajax'),
    path('pos/cierre-sesion/', views.cierre_sesion_pos_ajax, name='cierre_sesion_pos_ajax'),
    path('pos/cierre-sesion/<int:sesion_id>/', views.cierre_sesion_pos_por_id_ajax, name='cierre_sesion_pos_por_id_ajax'),
    path('cortes-caja/imprimir/<int:sesion_id>/', views.imprimir_corte_ticket, name='imprimir_corte_ticket'),
    
    # Corte Z
    path('cortes-caja/corte-z/generar/', views.generar_corte_z_ajax, name='generar_corte_z_ajax'),
    path('cortes-caja/corte-z/historial/', views.historial_cortes_z_ajax, name='historial_cortes_z_ajax'),
    path('cortes-caja/corte-z/imprimir/<int:corte_z_id>/', views.imprimir_corte_z_ticket, name='imprimir_corte_z_ticket'),
    path('cortes-caja/devolucion-pedido/<int:pedido_id>/', views.api_devolucion_pedido, name='api_devolucion_pedido'),
    path('cortes-caja/devolucion-partida/<int:detalle_id>/', views.api_devolucion_partida, name='api_devolucion_partida'),

    # 11. Módulo de Reportes de Ventas
    path('reportes/', views.reportes_ventas, name='reportes_ventas'),
    path('reportes/exportar-excel/', views.exportar_reporte_ventas_excel, name='exportar_reporte_ventas_excel'),
]