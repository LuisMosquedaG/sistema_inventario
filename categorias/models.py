from django.db import models
from panel.models import Empresa  # <--- IMPORTANTE: Importar Empresa

class Categoria(models.Model):
    nombre = models.CharField(max_length=150, verbose_name="Nombre de la Categoría")
    
    # --- NUEVO CAMPO MULTI-TENANCY ---
    empresa = models.ForeignKey(
        Empresa, 
        on_delete=models.CASCADE, 
        null=True, 
        blank=True, 
        verbose_name="Empresa",
        related_name='categorias_catalogo' # <--- AGREGAR ESTO (nombre diferente)
    )
    
    def __str__(self):
        return self.nombre

    class Meta:
        verbose_name = "Categoría"
        verbose_name_plural = "Categorías"
        ordering = ['nombre']

class Subcategoria(models.Model):
    nombre = models.CharField(max_length=150, verbose_name="Nombre de la Subcategoría")
    categoria = models.ForeignKey(Categoria, related_name='subcategorias', on_delete=models.CASCADE, verbose_name="Categoría Padre")
    
    # --- NUEVO CAMPO MULTI-TENANCY ---
    empresa = models.ForeignKey(
        Empresa, 
        on_delete=models.CASCADE, 
        null=True, 
        blank=True, 
        verbose_name="Empresa"
    )

    def __str__(self):
        return self.nombre

    class Meta:
        verbose_name = "Subcategoría"
        verbose_name_plural = "Subcategorías"
        ordering = ['nombre']

class ListaPrecioCosto(models.Model):
    TIPO_CHOICES = [
        ('precio', 'Precio'),
        ('costo', 'Costo'),
    ]
    nombre = models.CharField(max_length=150, verbose_name="Nombre de la Lista")
    porcentaje_extra = models.DecimalField(max_digits=10, decimal_places=2, default=0.00, verbose_name="Porcentaje Extra (%)")
    monto_extra = models.DecimalField(max_digits=10, decimal_places=2, default=0.00, verbose_name="Monto Extra ($)")
    tipo = models.CharField(max_length=10, choices=TIPO_CHOICES, default='precio', verbose_name="Tipo")
    
    dias_semana = models.CharField(max_length=50, blank=True, null=True, default="", verbose_name="Días de la semana")
    hora_inicio = models.TimeField(null=True, blank=True, verbose_name="Hora de Inicio")
    hora_fin = models.TimeField(null=True, blank=True, verbose_name="Hora de Fin")
    activo = models.BooleanField(default=True, verbose_name="Activo")

    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, null=True, blank=True, verbose_name="Empresa")
    fecha_creacion = models.DateTimeField(auto_now_add=True)

    @property
    def dias_display(self):
        if not self.dias_semana:
            return ""
        mapa_dias = {
            '0': 'Lu',
            '1': 'Ma',
            '2': 'Mi',
            '3': 'Ju',
            '4': 'Vi',
            '5': 'Sá',
            '6': 'Do'
        }
        parts = [mapa_dias.get(d.strip()) for d in self.dias_semana.split(',') if d.strip() in mapa_dias]
        return ", ".join(parts)

    def esta_activa_ahora(self, ahora=None):
        """
        Verifica si la lista de precios está activa en el día y/u horario actual.
        - Si la lista está desactivada (activo=False): False.
        - Sin días ni horario configurados: False (lista de uso manual).
        - Solo días configurados: activa todo el día en los días seleccionados.
        - Solo horario (hora_inicio y hora_fin): activa todos los días en ese rango horario.
        - Ambos configurados: valida día y rango horario (incluyendo cruce de medianoche).
        """
        if not self.activo:
            return False

        dias_permitidos = []
        if self.dias_semana:
            for d in self.dias_semana.split(','):
                if d.strip().isdigit():
                    dias_permitidos.append(int(d.strip()))

        tiene_dias = len(dias_permitidos) > 0
        tiene_horario = self.hora_inicio is not None and self.hora_fin is not None

        if not tiene_dias and not tiene_horario:
            return False

        from django.utils import timezone
        if ahora is None:
            ahora = timezone.localtime(timezone.now())
        dia_semana_actual = ahora.weekday()  # 0 = Lunes, 6 = Domingo
        hora_actual = ahora.time()

        # Caso A: Solo días configurados (aplica todo el día)
        if tiene_dias and not tiene_horario:
            return dia_semana_actual in dias_permitidos

        # Caso B: Solo horario configurado (aplica todos los días)
        if tiene_horario and not tiene_dias:
            if self.hora_inicio <= self.hora_fin:
                return self.hora_inicio <= hora_actual <= self.hora_fin
            return hora_actual >= self.hora_inicio or hora_actual <= self.hora_fin

        # Caso C: Días y horario configurados
        if self.hora_inicio <= self.hora_fin:
            if dia_semana_actual in dias_permitidos:
                return self.hora_inicio <= hora_actual <= self.hora_fin
            return False
        else:
            # El rango cruza la medianoche (e.g. 23:00 a 05:00)
            if dia_semana_actual in dias_permitidos and hora_actual >= self.hora_inicio:
                return True
            dia_ayer = (dia_semana_actual - 1) % 7
            if dia_ayer in dias_permitidos and hora_actual <= self.hora_fin:
                return True
            return False

    def calcular_precio_producto(self, producto):
        """
        Calcula el precio de venta efectivo de un producto bajo esta lista de precios.
        1. Si el artículo tiene un precio específico guardado en `producto.precios_lista`
           con el mismo nombre de esta lista, usa ese monto.
        2. De lo contrario, calcula automáticamente:
           precio_base + (precio_base * porcentaje_extra / 100) + monto_extra.
        """
        from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

        precio_base = Decimal(str(producto.precio_venta or 0))
        nombre_lista_norm = (self.nombre or '').strip().lower()

        precios_articulo = getattr(producto, 'precios_lista', None) or []
        if isinstance(precios_articulo, list) and nombre_lista_norm:
            for item in precios_articulo:
                if isinstance(item, dict) and 'nombre' in item and 'monto' in item:
                    if str(item.get('nombre', '')).strip().lower() == nombre_lista_norm:
                        try:
                            monto_esp = Decimal(str(item['monto']))
                            return max(Decimal('0.00'), monto_esp.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP))
                        except (InvalidOperation, ValueError, TypeError):
                            break

        porc = Decimal(str(self.porcentaje_extra or 0))
        monto_fijo = Decimal(str(self.monto_extra or 0))
        calculado = precio_base + (precio_base * porc / Decimal('100')) + monto_fijo
        return max(Decimal('0.00'), calculado.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP))

    def __str__(self):
        return f"{self.nombre} ({self.get_tipo_display()})"

    class Meta:
        verbose_name = "Lista de Precio/Costo"
        verbose_name_plural = "Listas de Precios/Costos"
        ordering = ['nombre']
