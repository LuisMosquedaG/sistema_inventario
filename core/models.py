from django.db import models, IntegrityError
from django.db.models import F, Sum 
from panel.models import Empresa
from decimal import Decimal

class Categoria(models.Model):
    nombre = models.CharField(max_length=100)
    empresa = models.ForeignKey(
        Empresa, 
        on_delete=models.CASCADE, 
        null=True, 
        blank=True, 
        verbose_name="Empresa (Tenant)",
        related_name='categorias_core' # <--- AGREGAR ESTO
    )

    def __str__(self):
        return self.nombre

def upload_to_producto_imagen(instance, filename):
    subdominio = 'default'
    if instance.empresa:
        subdominio = instance.empresa.subdominio
    return f'tenants/{subdominio}/productos/{filename}'

class Producto(models.Model):
    imagen = models.ImageField(upload_to=upload_to_producto_imagen, blank=True, null=True, verbose_name="Imagen")
    # --- 1. IDENTIFICACIÓN ---
    clave = models.CharField(max_length=100, blank=True, null=True, verbose_name="Clave")
    nombre = models.CharField(max_length=200)
    descripcion = models.TextField(blank=True, null=True)
    
    TIPO_OPCIONES = [
        ('producto', 'Producto'),
        ('servicio', 'Servicio'),
    ]
    tipo = models.CharField(max_length=20, choices=TIPO_OPCIONES, default='producto', verbose_name="Tipo")

    ABASTECIMIENTO_OPCIONES = [
        ('stock', 'Stock'),
        ('produccion', 'Producción'),
        ('compra', 'Compra'),
    ]
    tipo_abastecimiento = models.CharField(
        max_length=20, 
        choices=ABASTECIMIENTO_OPCIONES, 
        default='compra', 
        verbose_name="Tipo de Abastecimiento"
    )

    ESTADO_OPCIONES = [
        ('activo', 'Activo'),
        ('inactivo', 'Inactivo'),
        ('descontinuado', 'Descontinuado'),
        ('revision', 'Revisión'),
    ]
    estado = models.CharField(max_length=20, choices=ESTADO_OPCIONES, default='activo', verbose_name="Estado")

    # --- 2. CLASIFICACIÓN ---
    categoria = models.CharField(max_length=100, blank=True, null=True, verbose_name="Categoría")
    subcategoria = models.CharField(max_length=100, blank=True, null=True, verbose_name="Subcategoría")
    marca = models.CharField(max_length=100, blank=True, null=True, verbose_name="Marca")
    modelo = models.CharField(max_length=100, blank=True, null=True, verbose_name="Modelo")
    linea = models.CharField(max_length=100, blank=True, null=True, verbose_name="Línea")
    UNIDAD_OPCIONES = [
        ('H87', 'H87 (Pieza)'),
        ('XBX', 'XBX (Caja)'),
        ('XPK', 'XPK (Paquete)'),
        ('DZN', 'DZN (Docena)'),
        ('XPL', 'XPL (Tarima / Pallet)'),
        ('XSA', 'XSA (Saco / Costal)'),
        ('XRO', 'XRO (Rollo)'),
        ('XKI', 'XKI (Kit)'),
        ('XLT', 'XLT (Lote)'),
        ('XBA', 'XBA (Barril)'),
        ('KGM', 'KGM (Kilogramo)'),
        ('GRM', 'GRM (Gramo)'),
        ('LTR', 'LTR (Litro)'),
        ('MLT', 'MLT (Mililitro)'),
        ('MTR', 'MTR (Metro)'),
        ('MTK', 'MTK (Metro cuadrado)'),
        ('MTQ', 'MTQ (Metro cúbico)'),
        ('E48', 'E48 (Unidad de servicio)'),
    ]
    unidad_medida = models.CharField(
        max_length=50, 
        choices=UNIDAD_OPCIONES,
        default="H87", 
        verbose_name="Unidad de Medida"
    )
    iva = models.DecimalField(max_digits=5, decimal_places=2, default=0.00, blank=True, verbose_name="IVA (%)", help_text="Impuesto al Valor Agregado")
    ieps = models.DecimalField(max_digits=5, decimal_places=2, default=0.00, blank=True, verbose_name="IEPS (%)", help_text="Impuesto Especial sobre Producción y Servicios")
    tiene_iva = models.BooleanField(default=True, verbose_name="Tiene IVA")

    # --- 3. INVENTARIO Y LOGÍSTICA (CAMBIOS) ---
    precio_costo = models.DecimalField(max_digits=10, decimal_places=2)
    ultimo_costo = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'), blank=True, null=True, verbose_name="Último Costo")
    costo_promedio = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'), blank=True, null=True, verbose_name="Costo Promedio")
    precio_venta = models.DecimalField(max_digits=10, decimal_places=2)
    
    # --- ELIMINADO: stock_actual (ahora está en el modelo Inventario) ---
    
    stock_minimo = models.IntegerField(default=0, verbose_name="Stock Mínimo")
    stock_maximo = models.IntegerField(default=1000, verbose_name="Stock Máximo")
    
    maneja_lote = models.BooleanField(default=False, verbose_name="Maneja Lote")
    maneja_serie = models.BooleanField(default=False, verbose_name="Maneja No. Serie")
    maneja_caducidad = models.BooleanField(default=False, verbose_name="Maneja Caducidad")
    maneja_fifo = models.BooleanField(default=False, verbose_name="Maneja FIFO (PEPS)")
    maneja_lifo = models.BooleanField(default=False, verbose_name="Maneja LIFO (UEPS)")
    maneja_fefo = models.BooleanField(default=False, verbose_name="Maneja FEFO (PCPS)")
    mostrar_en_pos = models.BooleanField(default=True, verbose_name="Mostrar en POS")
    permite_documentos = models.BooleanField(default=False, verbose_name="Permite Documentos")
    permitir_modificadores = models.BooleanField(default=False, verbose_name="Permitir Modificadores")
    requiere_produccion = models.BooleanField(default=True, verbose_name="Requiere Proceso de Producción")
    
    fecha_creacion = models.DateTimeField(auto_now_add=True)
    empresa = models.ForeignKey('panel.Empresa', on_delete=models.CASCADE, null=True, blank=True, verbose_name="Empresa")
    
    # NUEVO: Vínculo al Test de Calidad (Módulo Producción)
    test_calidad = models.ForeignKey('produccion.Test', on_delete=models.SET_NULL, null=True, blank=True, verbose_name="Test de Calidad")
    
    # Clase de Costo predeterminada (Estilo SAP CO-OM / CO-CCA)
    clase_costo_predeterminada = models.ForeignKey(
        'centros_costos.ClaseCosto',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='productos',
        verbose_name="Clase de Costo Predeterminada"
    )

    precios_lista = models.JSONField(default=list, blank=True, verbose_name="Lista de Precios Extra")
    costos_lista = models.JSONField(default=list, blank=True, verbose_name="Lista de Costos Extra")

    def __str__(self):
        return f"{self.nombre}"

    # --- NUEVO: PROPIEDAD PARA CALCULAR STOCK TOTAL EN TODOS LOS ALMACENES ---
    @property
    def stock_total(self):
        # Importamos aquí localmente para evitar errores circulares al cargar el archivo
        from almacenes.models import Inventario
        total = Inventario.objects.filter(producto=self).aggregate(total=Sum('cantidad'))['total']
        return total if total is not None else 0
    
    @property
    def stock_disponible(self):
        """
        Calcula el stock que realmente está libre para vender.
        (Total Físico - Total Reservado en Pedidos)
        """
        from almacenes.models import Inventario
        inventarios = Inventario.objects.filter(producto=self)
        
        total_fisico = inventarios.aggregate(total=Sum('cantidad'))['total'] or 0
        total_reservado = inventarios.aggregate(res=Sum('reservado'))['res'] or 0
        
        return total_fisico - total_reservado

    @property
    def stock_reservado(self):
        """
        Retorna el total de unidades reservadas en pedidos para este producto.
        """
        from almacenes.models import Inventario
        total_reservado = Inventario.objects.filter(
            producto=self
        ).aggregate(res=Sum('reservado'))['res'] or 0
        return total_reservado

    @property
    def costo_promedio_global(self):
        return self.recalcular_costo_promedio_global(save=False)

    def recalcular_costo_promedio_global(self, save=True):
        from almacenes.models import Inventario
        inventarios = Inventario.objects.filter(producto=self, cantidad__gt=0)
        total_unidades = sum(i.cantidad for i in inventarios)

        if total_unidades > 0:
            total_valor = sum(Decimal(str(i.cantidad)) * Decimal(str(i.costo_promedio)) for i in inventarios)
            nuevo_prom = (total_valor / Decimal(str(total_unidades))).quantize(Decimal('0.01'))
        else:
            nuevo_prom = self.ultimo_costo if (self.ultimo_costo and self.ultimo_costo > 0) else self.precio_costo

        self.costo_promedio = nuevo_prom
        if save and self.pk:
            Producto.objects.filter(pk=self.pk).update(costo_promedio=nuevo_prom)
        return nuevo_prom

    def save(self, *args, **kwargs):
        # Exclusión mutua entre FIFO, LIFO y FEFO
        if self.maneja_fifo:
            self.maneja_lifo = False
            self.maneja_fefo = False
        elif self.maneja_lifo:
            self.maneja_fefo = False

        # 1. Ver si existe en BD para comparar costo antes de guardar
        old_cost = None
        if self.pk:
            try:
                old_cost = Producto.objects.filter(pk=self.pk).values_list('precio_costo', flat=True).first()
            except Exception:
                pass
                
        super().save(*args, **kwargs)
        
        # 2. Si el costo cambió o es nuevo, y se usa en recetas, actualizar padres
        if old_cost is None or old_cost != self.precio_costo:
            parents = [r.producto_padre for r in self.usado_en.all()]
            for parent in parents:
                parent.recalcular_costo_desde_receta()

    @property
    def es_descuento_directo_receta(self):
        """
        Retorna True cuando el artículo es de tipo Producción, tiene el switch 'Producción'
        apagado (requiere_produccion=False) y cuenta con receta configurada.
        En este modo no pasa por el módulo de Producción: sus insumos se descuentan
        directamente del inventario y se registran en el Kárdex al vender/entregar.
        """
        return (
            self.tipo_abastecimiento == 'produccion'
            and not self.requiere_produccion
            and self.receta.exists()
        )

    def calcular_stock_disponible_receta(self, almacenes=None):
        """
        Calcula cuántas unidades de este artículo pueden surtirse directamente
        según el stock disponible actual de los componentes de su receta.
        Si se pasa `almacenes` (queryset o lista), evalúa solo en esos almacenes.
        """
        import math
        from decimal import Decimal
        from almacenes.models import Inventario

        receta_items = list(self.receta.select_related('componente').all())
        if not receta_items:
            return Decimal('0')

        max_posible = None
        for r in receta_items:
            comp = r.componente
            if comp.tipo == 'servicio':
                continue
            cant_req = Decimal(str(r.cantidad or 0))
            if cant_req <= 0:
                continue

            if almacenes is not None:
                invs = Inventario.objects.filter(producto=comp, almacen__in=almacenes)
                disp_comp = sum((Decimal(str(i.cantidad)) - Decimal(str(i.reservado))) for i in invs)
            else:
                disp_comp = Decimal(str(comp.stock_disponible))

            disp_comp = max(Decimal('0'), disp_comp)
            posibles = math.floor(float(disp_comp / cant_req))
            if max_posible is None or posibles < max_posible:
                max_posible = posibles

        return Decimal(str(max_posible if max_posible is not None else 0))

    @property
    def stock_disponible_por_receta(self):
        return self.calcular_stock_disponible_receta()

    def recalcular_costo_desde_receta(self):
        """ Recalcula el costo del producto padre en base a los componentes de su receta """
        if self.tipo_abastecimiento == 'produccion':
            from decimal import Decimal
            receta = self.receta.all()
            if receta.exists():
                costo_total = Decimal('0.00')
                for r in receta:
                    costo_total += Decimal(r.componente.precio_costo) * Decimal(r.cantidad)
                self.precio_costo = costo_total
                self.save(update_fields=['precio_costo'])

ESTADO_COMPRA_CHOICES = [
    ('borrador', 'Borrador'),
    ('aprobada', 'Aprobada'),
    ('recibida', 'Recibida'),
    ('cancelada', 'Cancelada'),
]

class Transaccion(models.Model):
    TIPO_CHOICES = [
        ('compra', 'Compra'),
        ('venta', 'Venta'),
        ('ajuste', 'Ajuste'),
        ('produccion', 'Producción'),
    ]
    
    producto = models.ForeignKey(Producto, on_delete=models.CASCADE)
    almacen = models.ForeignKey('almacenes.Almacen', on_delete=models.CASCADE, verbose_name="Almacén")

    proveedor = models.ForeignKey(
        'proveedores.Proveedor', 
        on_delete=models.SET_NULL, 
        null=True, 
        blank=True, 
        verbose_name="Proveedor"
    )
    
    tipo = models.CharField(max_length=10, choices=TIPO_CHOICES)
    cantidad = models.IntegerField()
    total = models.DecimalField(max_digits=10, decimal_places=2, default=0.00)
    fecha = models.DateTimeField(auto_now_add=True)
    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, null=True, blank=True, verbose_name="Empresa (Tenant)")
    
    usuario = models.ForeignKey('auth.User', on_delete=models.SET_NULL, null=True, blank=True, verbose_name="Usuario")
    referencia = models.CharField(max_length=100, blank=True, null=True, verbose_name="Referencia")
    lote = models.CharField(max_length=100, blank=True, null=True, verbose_name="Lote")
    serie = models.CharField(max_length=100, blank=True, null=True, verbose_name="Serie")
    extras_data = models.JSONField(default=list, blank=True, null=True, verbose_name="Datos Extras (Lotes/Series)")
    quitar_reserva = models.IntegerField(default=0, verbose_name="Quitar Reserva")

    estado = models.CharField(
        max_length=20, 
        choices=ESTADO_COMPRA_CHOICES, 
        default='borrador', 
        verbose_name="Estado"
    )

    def save(self, *args, **kwargs):
        from decimal import Decimal
        from almacenes.models import Inventario 
        
        # --- IMPORTANTE: Importamos F e IntegrityError para la concurrencia ---
        from django.db.models import F
        from django.db import IntegrityError
        
        # --- 1. LÓGICA DE PRECIOS ---
        costo_unitario_compra = Decimal('0.00')

        if self.tipo == 'compra':
            if self.cantidad > 0:
                costo_unitario_compra = Decimal(self.total) / Decimal(self.cantidad)
            else:
                costo_unitario_compra = Decimal(self.producto.precio_costo)

            # Actualizamos precio costo referencia y último costo
            self.producto.ultimo_costo = costo_unitario_compra
            self.producto.precio_costo = costo_unitario_compra
            self.producto.save(update_fields=['ultimo_costo', 'precio_costo'])
            self.total = Decimal(self.cantidad) * costo_unitario_compra

        elif self.tipo == 'venta':
            if self.total == 0:
                self.total = Decimal(self.cantidad) * Decimal(self.producto.precio_venta)
            costo_unitario_compra = Decimal(self.producto.precio_costo)
        
        elif self.tipo == 'produccion' or self.tipo == 'ajuste':
            costo_unitario_compra = Decimal(self.producto.precio_costo)

        # --- 2. GESTIÓN DE STOCK ---
        
        # CASO A: COMPRA RECIBIDA o AJUSTE POSITIVO
        if (self.tipo == 'compra' and self.estado == 'recibida') or \
           ((self.tipo == 'ajuste' or self.tipo == 'produccion') and self.cantidad > 0):
            
            if self.producto.tipo != 'servicio':
                Inventario.registrar_ingreso(
                    almacen=self.almacen,
                    producto=self.producto,
                    cantidad_ingreso=abs(self.cantidad),
                    costo_unitario=costo_unitario_compra,
                    referencia=self.referencia or f"{self.get_tipo_display()} {self.id}",
                    lote=self.lote,
                    serie=self.serie,
                    usuario=self.usuario
                )

        # CASO B: VENTA o AJUSTE NEGATIVO
        elif self.tipo == 'venta' or \
             ((self.tipo == 'ajuste' or self.tipo == 'produccion') and self.cantidad < 0):
            
            # Gestionamos el stock solo si NO es un servicio
            if self.producto.tipo != 'servicio':
                try:
                    # Solo descontar reserva si se indicó explícitamente en quitar_reserva
                    q_res = self.quitar_reserva

                    extras_out = list(self.extras_data) if self.extras_data else []
                    Inventario.registrar_salida(
                        almacen=self.almacen,
                        producto=self.producto,
                        cantidad_salida=abs(self.cantidad),
                        referencia=self.referencia or f"{self.get_tipo_display()} {self.id}",
                        usuario=self.usuario,
                        extras_data=extras_out,
                        quitar_reserva=q_res
                    )
                    if extras_out and not self.extras_data:
                        self.extras_data = extras_out
                        lotes_usados = [str(item.get('lote')) for item in extras_out if item.get('lote')]
                        if lotes_usados and not self.lote:
                            self.lote = ", ".join(dict.fromkeys(lotes_usados))
                except Exception as e:
                    raise e
        
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.tipo} - {self.producto.nombre} x{self.cantidad} ({self.almacen.nombre})"
    
class DetalleReceta(models.Model):
    """ Define qué componentes necesita un producto para ser producido """
    # USAMOS 'Producto' ENTRE COMILLAS PARA EVITAR ERRORES DE ORDEN
    producto_padre = models.ForeignKey('Producto', on_delete=models.CASCADE, related_name='receta', verbose_name="Producto Final (Ensamblado)")
    componente = models.ForeignKey('Producto', on_delete=models.PROTECT, related_name='usado_en', verbose_name="Componente")
    cantidad = models.DecimalField(max_digits=12, decimal_places=4, default=1.0000, verbose_name="Cantidad Requerida")

    class Meta:
        unique_together = ('producto_padre', 'componente') # Evitar duplicados

    def __str__(self):
        return f"{self.producto_padre.nombre} <-> {self.componente.nombre} (x{self.cantidad})"

class ModificadorProducto(models.Model):
    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, verbose_name="Empresa")
    producto_padre = models.ForeignKey('Producto', on_delete=models.CASCADE, related_name='modificadores', verbose_name="Producto Principal")
    producto_modificador = models.ForeignKey('Producto', on_delete=models.CASCADE, related_name='modificadores_asociados', verbose_name="Producto Modificador")
    
    permite_extra = models.BooleanField(default=True, verbose_name="Permite Extra (+)")
    permite_sin = models.BooleanField(default=True, verbose_name="Permite Sin (-)")
    
    precio_extra = models.DecimalField(max_digits=12, decimal_places=2, default=0.00, verbose_name="Precio Extra")
    cantidad_modificadora = models.DecimalField(max_digits=12, decimal_places=4, default=1.0000, verbose_name="Cantidad Modificadora")

    class Meta:
        verbose_name = "Modificador de Producto"
        verbose_name_plural = "Modificadores de Productos"
        unique_together = ('producto_padre', 'producto_modificador')

    def __str__(self):
        return f"Modificador {self.producto_modificador.nombre} para {self.producto_padre.nombre}"

class CodigoBarrasAdicional(models.Model):
    producto = models.ForeignKey(Producto, on_delete=models.CASCADE, related_name='barcodes', verbose_name="Producto")
    codigo = models.CharField(max_length=100, unique=True, verbose_name="Código de Barras")

    class Meta:
        verbose_name = "Código de Barras Adicional"
        verbose_name_plural = "Códigos de Barras Adicionales"

    def __str__(self):
        return f"{self.codigo} -> {self.producto.nombre}"

class ConversionUnidad(models.Model):
    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, verbose_name="Empresa")
    producto = models.ForeignKey(Producto, on_delete=models.CASCADE, related_name='conversiones', verbose_name="Producto")
    unidad_destino = models.CharField(max_length=50, verbose_name="Unidad / Presentación")
    factor_equivalencia = models.DecimalField(max_digits=12, decimal_places=4, default=1.0000, verbose_name="Equivalencia en Unidad Base")
    precio_venta = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True, verbose_name="Precio de Venta Presentación")
    codigo_barras = models.CharField(max_length=100, blank=True, null=True, verbose_name="Código de Barras Presentación")
    activo = models.BooleanField(default=True, verbose_name="Activo")
    fecha_creacion = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Conversión de Unidad"
        verbose_name_plural = "Conversiones de Unidades"
        unique_together = ('producto', 'unidad_destino')

    def __str__(self):
        return f"1 {self.unidad_destino} = {self.factor_equivalencia} {self.producto.unidad_medida} ({self.producto.nombre})"

    @property
    def unidad_destino_display(self):
        return dict(Producto.UNIDAD_OPCIONES).get(self.unidad_destino, self.unidad_destino)

    @property
    def unidad_destino_nombre(self):
        import re
        display = self.unidad_destino_display
        m = re.search(r'\((.*?)\)', display)
        return m.group(1) if m else display

    @property
    def precio_efectivo(self):
        if self.precio_venta is not None:
            return self.precio_venta
        if self.producto and self.producto.precio_venta:
            return self.factor_equivalencia * self.producto.precio_venta
        return Decimal('0.00')
