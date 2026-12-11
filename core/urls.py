from django.urls import path
from . import views

urlpatterns = [
    # Esta ruta mantiene activo el Punto de Venta que creamos al principio (en core)
    path('vender/', views.punto_de_venta, name='punto_de_venta'),
    path('api/crear-producto/', views.crear_producto_ajax, name='crear_producto_ajax'),
    path('api/crear-producto-rapido/', views.crear_producto_rapido, name='crear_producto_rapido'),
    path('api/producto/<int:producto_id>/', views.obtener_producto_json, name='obtener_producto'),
    path('api/actualizar-producto/<int:producto_id>/', views.actualizar_producto_ajax, name='actualizar_producto'),
    path('api/eliminar-producto/<int:producto_id>/', views.eliminar_producto_ajax, name='eliminar_producto_ajax'),
    path('api/actualizar-precio-producto/<int:producto_id>/', views.actualizar_precio_producto, name='actualizar_precio_producto'),
    path('api/detalle-producto/<int:producto_id>/', views.api_detalle_producto_inventario, name='api_detalle_producto'),
    path('api/detalle-documento/', views.api_detalle_documento, name='api_detalle_documento'),
    path('api/guardar-receta/', views.guardar_receta, name='guardar_receta'),
    path('api/ejecutar-prod/', views.ejecutar_produccion, name='ejecutar_produccion'),
    path('api/receta/<int:producto_id>/', views.obtener_receta, name='obtener_receta'),
    
    # Importador y Exportador
    path('descargar-plantilla/', views.descargar_plantilla_articulos, name='descargar_plantilla_articulos'),
    path('descargar-plantilla-recetas/', views.descargar_plantilla_recetas, name='descargar_plantilla_recetas'),
    path('importar/', views.importar_articulos_ajax, name='importar_articulos_ajax'),
    path('importar-recetas/', views.importar_recetas_ajax, name='importar_recetas_ajax'),
    path('exportar-existencias/', views.exportar_existencias_excel, name='exportar_existencias_excel'),
    
    # Conversiones de Unidad (Múltiples Presentaciones)
    path('api/conversiones/<int:producto_id>/', views.api_listar_conversiones, name='api_listar_conversiones'),
    path('api/conversiones/guardar/', views.api_guardar_conversion, name='api_guardar_conversion'),
    path('api/conversiones/eliminar/<int:conversion_id>/', views.api_eliminar_conversion, name='api_eliminar_conversion'),
    
    # Solicitud de Compra Automática por Stock Mínimo
    path('api/articulos-stock-minimo/', views.api_articulos_stock_minimo, name='api_articulos_stock_minimo'),
    path('api/crear-solicitud-stock-minimo/', views.api_crear_solicitud_stock_minimo, name='api_crear_solicitud_stock_minimo'),
    path('api/buscar-productos/', views.api_buscar_productos, name='api_buscar_productos'),
]
