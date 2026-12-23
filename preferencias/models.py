from django.db import models
from django.contrib.auth.models import User
from panel.models import Empresa


class Moneda(models.Model):
    nombre = models.CharField(max_length=50, verbose_name="Nombre de la Moneda")
    siglas = models.CharField(max_length=5, verbose_name="Siglas (ej. MXN)")
    simbolo = models.CharField(max_length=5, verbose_name="Símbolo (ej. $)")
    factor = models.DecimalField(max_digits=10, decimal_places=4, default=1.0000, verbose_name="Factor de Conversión")
    
    # Responsable y Empresa
    responsable = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, verbose_name="Responsable")
    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, null=True, blank=True, verbose_name="Empresa")
    
    fecha_creacion = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.nombre} ({self.siglas})"

    class Meta:
        verbose_name = "Moneda"
        verbose_name_plural = "Monedas"
        ordering = ['nombre']


class Rol(models.Model):
    nombre = models.CharField(max_length=80, verbose_name="Nombre del Rol")
    descripcion = models.CharField(max_length=255, blank=True, null=True, verbose_name="Descripción")
    activo = models.BooleanField(default=True, verbose_name="Activo")
    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, verbose_name="Empresa")
    fecha_creacion = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Rol"
        verbose_name_plural = "Roles"
        ordering = ['nombre']
        unique_together = ('empresa', 'nombre')

    def __str__(self):
        return f"{self.nombre} ({self.empresa})"


class PermisoRolModulo(models.Model):
    MODULO_CHOICES = [
        ('ventas', 'Ventas'),
        ('produccion', 'Producción'),
    ]

    rol = models.ForeignKey(Rol, on_delete=models.CASCADE, related_name='permisos_modulo')
    modulo = models.CharField(max_length=40, choices=MODULO_CHOICES, default='ventas')
    puede_ver = models.BooleanField(default=False)
    puede_crear = models.BooleanField(default=False)
    puede_editar = models.BooleanField(default=False)
    puede_eliminar = models.BooleanField(default=False)
    puede_aprobar = models.BooleanField(default=False)
    puede_imprimir = models.BooleanField(default=False)

    class Meta:
        verbose_name = "Permiso de Rol por Módulo"
        verbose_name_plural = "Permisos de Rol por Módulo"
        unique_together = ('rol', 'modulo')

    def __str__(self):
        return f"{self.rol.nombre} - {self.modulo}"


class AsignacionRolUsuario(models.Model):
    usuario = models.ForeignKey(User, on_delete=models.CASCADE, related_name='roles_empresa')
    rol = models.ForeignKey(Rol, on_delete=models.CASCADE, related_name='usuarios_asignados')
    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, related_name='asignaciones_roles')
    fecha_asignacion = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Asignación de Rol a Usuario"
        verbose_name_plural = "Asignaciones de Rol a Usuario"
        unique_together = ('usuario', 'empresa')

    def __str__(self):
        return f"{self.usuario.username} -> {self.rol.nombre}"


class PermisoRolAccion(models.Model):
    AREA_CHOICES = [
        ('ventas', 'Ventas'),
        ('compras', 'Compras'),
        ('produccion', 'Producción'),
        ('inventario', 'Inventario'),
        ('tesoreria', 'Tesorería'),
        ('recursos_humanos', 'Recursos Humanos'),
        ('inicio', 'Inicio'),
        ('centros_costos', 'Centros de Costos'),
    ]
    area = models.CharField(max_length=40, choices=AREA_CHOICES, default='ventas')
    submodulo = models.CharField(max_length=60)
    accion = models.CharField(max_length=60)
    permitido = models.BooleanField(default=False)
    rol = models.ForeignKey(Rol, on_delete=models.CASCADE, related_name='permisos_accion')

    class Meta:
        verbose_name = "Permiso de Rol por Acción"
        verbose_name_plural = "Permisos de Rol por Acción"
        unique_together = ('rol', 'area', 'submodulo', 'accion')

    def __str__(self):
        return f"{self.rol.nombre} - {self.area}.{self.submodulo}.{self.accion}: {self.permitido}"


class Sucursal(models.Model):
    nombre = models.CharField(max_length=150, verbose_name="Nombre de la Sucursal")
    calle = models.CharField(max_length=200, verbose_name="Calle")
    numero_exterior = models.CharField(max_length=50, verbose_name="Número Exterior")
    numero_interior = models.CharField(max_length=50, blank=True, null=True, verbose_name="Número Interior")
    colonia = models.CharField(max_length=150, verbose_name="Colonia")
    ciudad = models.CharField(max_length=150, verbose_name="Ciudad/Municipio")
    estado = models.CharField(max_length=100, verbose_name="Estado")
    pais = models.CharField(max_length=100, default="México", verbose_name="País")
    cp = models.CharField(max_length=10, verbose_name="Código Postal")
    cliente_defecto = models.ForeignKey(
        'clientes.Cliente',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        verbose_name="Cliente por Defecto (POS)",
        related_name='sucursales_defecto'
    )
    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, related_name='sucursales')
    fecha_creacion = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.nombre} ({self.empresa.nombre})"

    class Meta:
        verbose_name = "Sucursal"
        verbose_name_plural = "Sucursales"


class AsignacionSucursalUsuario(models.Model):
    usuario = models.ForeignKey(User, on_delete=models.CASCADE, related_name='sucursales_asignadas')
    sucursal = models.ForeignKey(Sucursal, on_delete=models.CASCADE, related_name='usuarios_asignados')
    es_predeterminada = models.BooleanField(default=False)
    fecha_asignacion = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Asignación de Sucursal a Usuario"
        verbose_name_plural = "Asignaciones de Sucursal a Usuario"
        unique_together = ('usuario', 'sucursal')

    def __str__(self):
        pred_suffix = " (Predeterminada)" if self.es_predeterminada else ""
        return f"{self.usuario.username} -> {self.sucursal.nombre}{pred_suffix}"


class UsuarioCorreoSMTP(models.Model):
    usuario = models.OneToOneField(User, on_delete=models.CASCADE, related_name='config_smtp', verbose_name="Usuario")
    smtp_host = models.CharField(max_length=255, blank=True, null=True, verbose_name="Servidor SMTP (Host)")
    smtp_port = models.IntegerField(default=587, verbose_name="Puerto SMTP")
    smtp_user = models.CharField(max_length=255, blank=True, null=True, verbose_name="Usuario SMTP (Correo)")
    smtp_password = models.CharField(max_length=255, blank=True, null=True, verbose_name="Contraseña SMTP")
    use_tls = models.BooleanField(default=True, verbose_name="Usar TLS")
    use_ssl = models.BooleanField(default=False, verbose_name="Usar SSL")
    email_remitente = models.EmailField(blank=True, null=True, verbose_name="Correo Remitente")
    nombre_remitente = models.CharField(max_length=255, blank=True, null=True, verbose_name="Nombre Remitente")

    creado_en = models.DateTimeField(auto_now_add=True)
    actualizado_en = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Configuración SMTP de Usuario"
        verbose_name_plural = "Configuraciones SMTP de Usuarios"

    def __str__(self):
        return f"SMTP: {self.usuario.username} ({self.smtp_user})"


class UsuarioTelegram(models.Model):
    usuario = models.OneToOneField(User, on_delete=models.CASCADE, related_name='config_telegram', verbose_name="Usuario")
    chat_id = models.CharField(max_length=100, blank=True, null=True, verbose_name="Chat ID de Telegram")
    activo = models.BooleanField(default=False, verbose_name="Recibir notificaciones de E-commerce")

    creado_en = models.DateTimeField(auto_now_add=True)
    actualizado_en = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Configuración Telegram de Usuario"
        verbose_name_plural = "Configuraciones Telegram de Usuarios"

    def __str__(self):
        return f"Telegram: {self.usuario.username} ({self.chat_id or 'sin chat_id'})"


class ConfiguracionEcommerce(models.Model):
    empresa = models.OneToOneField(Empresa, on_delete=models.CASCADE, related_name='config_ecommerce', verbose_name="Empresa")
    activo = models.BooleanField(default=True, verbose_name="Ecommerce Habilitado")
    solo_con_stock = models.BooleanField(default=False, verbose_name="Permitir pedidos solo con existencia")
    mostrar_solo_con_stock = models.BooleanField(default=False, verbose_name="Ocultar productos sin existencias")
    whatsapp_contacto = models.CharField(max_length=20, blank=True, null=True, verbose_name="WhatsApp para Notificaciones")
    mensaje_bienvenida = models.CharField(max_length=255, blank=True, null=True, default="¡Bienvenido a nuestro catálogo en línea!", verbose_name="Mensaje de Bienvenida")
    telegram_bot_token = models.CharField(max_length=255, blank=True, null=True, verbose_name="Token del Bot de Telegram")
    telegram_bot_username = models.CharField(max_length=150, blank=True, null=True, verbose_name="Usuario del Bot de Telegram")
    
    fecha_creacion = models.DateTimeField(auto_now_add=True)
    fecha_actualizacion = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Configuración de Ecommerce"
        verbose_name_plural = "Configuraciones de Ecommerce"

    def __str__(self):
        return f"Ecommerce: {self.empresa.nombre} ({'Activo' if self.activo else 'Inactivo'})"


class LogAccion(models.Model):
    empresa = models.ForeignKey(
        Empresa, on_delete=models.CASCADE, null=True, blank=True,
        related_name='logs_acciones', verbose_name="Empresa"
    )
    usuario = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='logs_acciones', verbose_name="Usuario"
    )
    usuario_nombre = models.CharField(max_length=150, blank=True, verbose_name="Nombre de Usuario")
    accion = models.CharField(max_length=40, db_index=True, verbose_name="Acción")
    modulo = models.CharField(max_length=80, db_index=True, verbose_name="Módulo")
    documento = models.CharField(max_length=255, blank=True, verbose_name="Documento")
    ip_address = models.GenericIPAddressField(null=True, blank=True, verbose_name="Dirección IP")
    fecha = models.DateTimeField(auto_now_add=True, db_index=True, verbose_name="Fecha y Hora")

    class Meta:
        verbose_name = "Log de Acción"
        verbose_name_plural = "Log de Acciones"
        ordering = ['-fecha']
        indexes = [
            models.Index(fields=['empresa', '-fecha']),
        ]

    def __str__(self):
        return f"[{self.fecha:%Y-%m-%d %H:%M}] {self.usuario_nombre} - {self.accion} ({self.modulo})"

