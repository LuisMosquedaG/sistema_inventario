import os
from django.db import models
from django.db.models.signals import post_delete
from django.dispatch import receiver
from django.conf import settings
from django.core.files.storage import FileSystemStorage
from django.contrib.auth.models import User
from django.utils import timezone
from decimal import Decimal
from panel.models import Empresa
from clientes.models import Cliente, ContactoCliente
from core.models import Producto


def get_pedido_doc_storage():
    return FileSystemStorage(location=str(settings.BASE_DIR / 'protected_media'))


def upload_to_pedido_documento(instance, filename):
    subdominio = 'default'
    if instance.empresa and instance.empresa.subdominio:
        subdominio = instance.empresa.subdominio
    elif instance.pedido and instance.pedido.empresa and instance.pedido.empresa.subdominio:
        subdominio = instance.pedido.empresa.subdominio
    pedido_id = instance.pedido_id or 'general'
    safe_name = os.path.basename(filename)
    return f'tenants/{subdominio}/pedidos/pedido_{pedido_id}/{safe_name}'

# Create your models here.

# ==========================================
# 1. MODELO: PEDIDO (CABECERA)
# ==========================================
class Pedido(models.Model):
    """Representa una orden de venta confirmada"""
    
    # DEFINIMOS LAS OPCIONES AL PRINCIPIO
    ESTADO_CHOICES = (
        ('borrador', 'Borrador'),       # Editable, recién creado
        ('revision', 'En Revisión'),    # Stock validado, pendiente de gestión visual
        ('confirmado', 'Confirmado'),   # Stock validado y reservado
        ('pendiente', 'Pendiente'),     # Falta stock (Compra/Producción)
        ('completo', 'Completo'),       # Todo listo para enviar
        ('cancelado', 'Cancelado'),
    )

    cliente = models.ForeignKey(Cliente, on_delete=models.CASCADE, verbose_name="Cliente")
    contacto = models.ForeignKey(
        ContactoCliente, 
        on_delete=models.SET_NULL,
        null=True, 
        blank=True, 
        verbose_name="Contacto Asignado",
        related_name='pedidos_asignados'
    )

    vendedor = models.ForeignKey(User, on_delete=models.CASCADE, verbose_name="Vendedor")
    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, null=True, blank=True, verbose_name="Empresa (Tenant)")
    sucursal = models.ForeignKey('preferencias.Sucursal', on_delete=models.SET_NULL, null=True, blank=True, verbose_name="Sucursal")
    centro_costo = models.ForeignKey(
        'centros_costos.CentroCosto',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='pedidos',
        verbose_name="Centro de Costos"
    )
    
    # Referencia a la cotización origen (opcional)
    cotizacion_origen_id = models.PositiveIntegerField(null=True, blank=True, verbose_name="ID Cotización")

    # NUEVOS CAMPOS: MONEDA Y TIPO DE CAMBIO
    moneda = models.ForeignKey('preferencias.Moneda', on_delete=models.SET_NULL, null=True, blank=True, verbose_name="Moneda")
    tipo_cambio = models.DecimalField(max_digits=10, decimal_places=4, default=Decimal('1.0000'), verbose_name="Tipo de Cambio")

    fecha_creacion = models.DateTimeField(default=timezone.now, verbose_name="Creado el")
    fecha_confirmacion = models.DateTimeField(null=True, blank=True, verbose_name="Confirmado el")
    aplica_iva = models.BooleanField(default=True, verbose_name="Aplica IVA")
    sesion_caja = models.ForeignKey(
        'ventas.SesionCajaPOS',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        verbose_name="Sesión de Caja POS",
        related_name="pedidos"
    )
    
    # ESTADO GENERAL DEL PEDIDO
    estado = models.CharField(max_length=20, choices=ESTADO_CHOICES, default='borrador')
    notas = models.TextField(blank=True, verbose_name="Notas internas")

    def __str__(self):
        return f"Pedido #{self.id} - {self.cliente}"

    canal = models.CharField(
        max_length=20,
        default='pedidos',
        choices=(
            ('pedidos', 'Pedidos'),
            ('pos', 'POS'),
            ('ecommerce', 'E-commerce'),
        ),
        verbose_name="Canal de Venta"
    )

    @property
    def canal_display(self):
        if self.canal in ['ecommerce', 'E-commerce'] or (self.notas and 'Ecommerce' in self.notas):
            return 'E-commerce'
        if self.canal in ['pos', 'POS'] or self.sesion_caja_id:
            return 'POS'
        return 'Pedidos'
    
    @property
    def total_pedido(self):
        """Calcula el total del pedido redondeando hacia arriba al centavo más cercano si hay milésimas"""
        total = self.calcular_total
        # Redondeo hacia arriba (Ceiling) a 2 decimales para evitar residuos de milésimas de centavo
        return total.quantize(Decimal('0.01'), rounding='ROUND_CEILING')

    @property
    def total_en_pesos(self):
        """Devuelve el total del pedido convertido a MXN usando el TC del pedido"""
        tc = self.tipo_cambio or Decimal('1.0000')
        return (self.total_pedido * tc).quantize(Decimal('0.01'))

    @property
    def total_pagado_en_pesos(self):
        """Suma de todos los pagos aplicados convertidos a MXN"""
        total_mxn = Decimal('0.00')
        for p in self.pagos.filter(estado='aplicado'):
            if p.monto_mxn is not None and p.monto_mxn > Decimal('0'):
                m_mxn = p.monto_mxn
            else:
                m_mxn = p.monto * (p.tipo_cambio or Decimal('1.0000'))
            total_mxn += Decimal(str(m_mxn))
        return total_mxn.quantize(Decimal('0.01'))

    @property
    def saldo_pendiente_en_pesos(self):
        """Diferencia en MXN entre el total del pedido y lo pagado en MXN"""
        saldo = self.total_en_pesos - self.total_pagado_en_pesos
        return max(Decimal('0.00'), saldo.quantize(Decimal('0.01')))
    
    @property
    def calcular_subtotal(self):
        total = Decimal('0')
        for detalle in self.detalles.all():
            total += detalle.subtotal
        return total

    @property
    def calcular_iva(self):
        total = Decimal('0')
        for detalle in self.detalles.all():
            total += detalle.iva_monto
        return total

    @property
    def calcular_total(self):
        return self.calcular_subtotal + self.calcular_iva
    
    @property
    def total_pagado(self):
        """Suma pagada expresada en la moneda original del pedido"""
        tc = self.tipo_cambio or Decimal('1.0000')
        if tc > 0:
            return (self.total_pagado_en_pesos / tc).quantize(Decimal('0.01'))
        return self.total_pagado_en_pesos

    @property
    def saldo_pendiente(self):
        """Saldo pendiente expresado en la moneda original del pedido"""
        tc = self.tipo_cambio or Decimal('1.0000')
        if tc > 0:
            return (self.saldo_pendiente_en_pesos / tc).quantize(Decimal('0.01'))
        return self.saldo_pendiente_en_pesos

    @property
    def pago_estado(self):
        """Calcula el estado de pago basado en los abonos registrados normalizados a MXN"""
        # Si el pedido tiene un crédito activo (con saldo > 0), su estado es 'credito'
        if self.creditos.filter(saldo__gt=0).exists():
            return 'credito'

        tot_mxn = self.total_en_pesos
        pag_mxn = self.total_pagado_en_pesos
        
        if pag_mxn <= 0:
            return 'pendiente'
        elif pag_mxn < (tot_mxn - Decimal('0.01')):
            return 'parcial'
        else:
            return 'pagado'

    @property
    def tiene_orden_venta(self):
        """Verifica si este pedido ya tiene al menos una orden de venta (salida) generada"""
        return self.ordenes_venta.exists()

    @property
    def estado_display(self):
        return dict(self.ESTADO_CHOICES).get(self.estado, self.estado)

    @property
    def porcentaje_avance(self):
        """Calcula el porcentaje de partidas que ya están listas (reservadas o completas)"""
        total = self.detalles.count()
        if total == 0:
            return 0
        # Consideramos avanzadas las partidas en estado 'completo' o 'reservado'
        # ya que ambas indican que el material ya está asegurado para el cliente.
        listos = self.detalles.filter(estado_linea__in=['completo', 'reservado']).count()
        return int((listos / total) * 100)

    @property
    def envio_status(self):
        """Obtiene el estado de la orden de salida asociada"""
        orden = self.ordenes_venta.order_by('-id').first()
        if not orden:
            return None
        
        if orden.estado == 'borrador':
            return 'Borrador'
        if orden.estado == 'aprobado' and orden.estado_entrega == 'pendiente':
            return 'Aprobado'
        
        # Mapeo manual para asegurar que coincida exactamente con lo pedido
        mapping = {
            'listo': 'Listo p/enviar',
            'transito': 'En tránsito',
            'entregado': 'Entregado',
            'cancelado': 'Cancelado',
        }
        return mapping.get(orden.estado_entrega, orden.get_estado_entrega_display())

    @property
    def envio_status_color(self):
        """Devuelve una clase CSS según el estado de envío"""
        status = self.envio_status
        if not status: return ""
        
        status = status.lower()
        if 'borrador' in status: return "status-borrador"
        if 'aprobado' in status: return "status-confirmado"
        if 'listo' in status: return "status-revision"
        if 'tránsito' in status: return "status-pendiente"
        if 'entregado' in status: return "status-completo"
        if 'cancelado' in status: return "status-cancelado"
        return "status-borrador"


# ==========================================
# 2. MODELO: DETALLE PEDIDO (PARTIDAS)
# ==========================================
class DetallePedido(models.Model):
    """Líneas de pedido con gestión de estado individual"""
    
    ESTADO_LINEA_CHOICES = (
        ('pendiente', 'Pendiente'),     
        ('reservado', 'Reservado'),     
        ('en_proceso', 'Aprobación'),   
        ('comprado', 'Comprado'),       
        ('compra', 'Compra'),           
        ('produccion', 'Producción'),   
        ('parcial', 'Parcial'),         
        ('completo', 'Completo'),       
    )

    pedido = models.ForeignKey('Pedido', related_name='detalles', on_delete=models.CASCADE)
    producto = models.ForeignKey(Producto, on_delete=models.CASCADE, verbose_name="Producto")
    cantidad_solicitada = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('1.00'), verbose_name="Cant. Solicitada")
    cantidad_entregada = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'), verbose_name="Cant. Entregada")
    precio_unitario = models.DecimalField(max_digits=10, decimal_places=2, verbose_name="Precio Unitario")
    estado_linea = models.CharField(max_length=20, choices=ESTADO_LINEA_CHOICES, default='pendiente')
    modificadores_json = models.TextField(blank=True, null=True, verbose_name="Modificadores Seleccionados")
    parent_line = models.ForeignKey(
        'self', 
        on_delete=models.CASCADE, 
        null=True, 
        blank=True, 
        related_name='lineas_hijas',
        verbose_name="Partida Original (Si fue dividida)"
    )

    def __str__(self):
        return f"{self.cantidad_solicitada} x {self.producto.nombre}"

    @property
    def subtotal(self):
        if self.precio_unitario is None:
            return Decimal('0')
        return Decimal(str(self.cantidad_solicitada)) * self.precio_unitario

    @property
    def iva_monto(self):
        if not self.pedido.aplica_iva:
            return Decimal('0')
        porc = self.producto.iva or Decimal('0')
        return self.subtotal * (porc / 100)

    @property
    def total(self):
        return self.subtotal + self.iva_monto

    @property
    def pendiente_entrega(self):
        return self.cantidad_solicitada - self.cantidad_entregada


# ==========================================
# 3. MODELO: DOCUMENTOS ADJUNTOS AL PEDIDO
# ==========================================
class DocumentoPedido(models.Model):
    """Documentos adjuntos (PDF, Word o Imagen) a un pedido, aislados por empresa (multi-tenant)."""
    ORIGEN_CHOICES = (
        ('ecommerce', 'E-commerce'),
        ('interno', 'Interno'),
    )

    pedido = models.ForeignKey(
        'Pedido',
        on_delete=models.CASCADE,
        related_name='documentos',
        verbose_name="Pedido"
    )
    empresa = models.ForeignKey(
        Empresa,
        on_delete=models.CASCADE,
        related_name='documentos_pedidos',
        verbose_name="Empresa (Tenant)"
    )
    producto = models.ForeignKey(
        Producto,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        verbose_name="Artículo Relacionado"
    )
    archivo = models.FileField(
        storage=get_pedido_doc_storage,
        upload_to=upload_to_pedido_documento,
        verbose_name="Archivo"
    )
    nombre_original = models.CharField(max_length=255, verbose_name="Nombre Original")
    extension = models.CharField(max_length=15, blank=True, verbose_name="Extensión")
    tamano = models.PositiveIntegerField(default=0, verbose_name="Tamaño (bytes)")
    origen = models.CharField(max_length=20, choices=ORIGEN_CHOICES, default='interno', verbose_name="Origen")
    subido_por = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        verbose_name="Subido por"
    )
    fecha_subida = models.DateTimeField(auto_now_add=True, verbose_name="Fecha de Subida")

    class Meta:
        verbose_name = "Documento de Pedido"
        verbose_name_plural = "Documentos de Pedidos"
        ordering = ['-fecha_subida', '-id']

    def __str__(self):
        return f"Pedido #{self.pedido_id} - {self.nombre_original}"


@receiver(post_delete, sender=DocumentoPedido)
def eliminar_archivo_fisico_documento_pedido(sender, instance, **kwargs):
    """Elimina el archivo físico del disco al borrar el documento del pedido."""
    if instance.archivo:
        try:
            path = instance.archivo.path
            if os.path.isfile(path):
                os.remove(path)
        except Exception:
            pass

