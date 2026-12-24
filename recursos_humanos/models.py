from decimal import Decimal
from django.db import models
from django.contrib.auth.models import User
from django.utils import timezone
from panel.models import Empresa
from django.core.files.storage import FileSystemStorage
from django.conf import settings
import os
from .encryption import EncryptedJSONField, EncryptedTextField

protected_storage = FileSystemStorage(location=str(settings.BASE_DIR / 'protected_media'))

def upload_to_beneficiario_doc(instance, filename):
    # Organizar por subdominio de empresa / tipo de documento
    subdominio = instance.empresa.subdominio
    return f'tenants/{subdominio}/beneficiarios/documentos/{filename}'

def upload_to_empleado_foto_referencia(instance, filename):
    subdominio = instance.empresa.subdominio if instance.empresa else 'default'
    return f'tenants/{subdominio}/empleados/rostro/{filename}'

class Empleado(models.Model):
    # Opciones
    GENERO_CHOICES = [
        ('H', 'Hombre'),
        ('M', 'Mujer'),
        ('NB', 'No binario'),
    ]
    ESTADO_CIVIL_CHOICES = [
        ('soltero', 'Soltero(a)'),
        ('casado', 'Casado(a)'),
        ('union_libre', 'Unión Libre'),
        ('divorciado', 'Divorciado(a)'),
        ('viudo', 'Viudo(a)'),
    ]
    ESTADO_EMPLEADO_CHOICES = [
        ('activo', 'Activo'),
        ('vacaciones', 'Vacaciones'),
        ('incapacidades', 'Incapacidades'),
        ('permiso', 'Permiso'),
        ('inactivo', 'Inactivo'),
        ('suspendido', 'Suspendido'),
        ('baja_temporal', 'Baja Temporal'),
        ('baja_definitiva', 'Baja Definitiva'),
    ]
    TIPO_CONTRATO_CHOICES = [
        ('01', '01 - Contrato de trabajo por tiempo indeterminado'),
        ('02', '02 - Contrato de trabajo por obra determinada'),
        ('03', '03 - Contrato de trabajo por tiempo determinado'),
        ('05', '05 - Contrato de trabajo sujeto a prueba'),
        ('06', '06 - Contrato de trabajo con capacitación inicial'),
    ]
    JORNADA_CHOICES = [
        ('diurna', 'Diurna'),
        ('nocturna', 'Nocturna'),
        ('mixta', 'Mixta'),
        ('parcial', 'Tiempo Parcial'),
    ]
    RIESGO_TRABAJO_CHOICES = [
        ('I', 'Clase I'),
        ('II', 'Clase II'),
        ('III', 'Clase III'),
        ('IV', 'Clase IV'),
        ('V', 'Clase V'),
    ]
    TIPO_TRABAJADOR_CHOICES = [
        ('base', 'Base'),
        ('eventual', 'Eventual'),
        ('confianza', 'Confianza'),
        ('sindicalizado', 'Sindicalizado'),
    ]
    FORMA_PAGO_CHOICES = [
        ('semanal', 'Semanal'),
        ('quincenal', 'Quincenal'),
        ('mensual', 'Mensual'),
    ]
    TIPO_SALARIO_CHOICES = [
        ('fijo', 'Fijo'),
        ('variable', 'Variable'),
        ('mixto', 'Mixto'),
    ]
    TIPO_CUENTA_CHOICES = [
        ('ahorro', 'Ahorro'),
        ('cheques', 'Cheques'),
        ('tarjeta', 'Tarjeta'),
    ]

    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, verbose_name="Empresa")
    sucursal = models.ForeignKey('preferencias.Sucursal', on_delete=models.SET_NULL, null=True, blank=True, verbose_name="Sucursal")
    creado_por = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='empleados_creados', verbose_name="Creado por")
    usuario = models.OneToOneField(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='empleado', verbose_name="Usuario de Acceso")
    
    # 1. IDENTIFICACIÓN Y DATOS PERSONALES
    num_empleado = models.CharField(max_length=20, default="", verbose_name="Número de Empleado")
    curp = models.CharField(max_length=18, default="", verbose_name="CURP")
    rfc = models.CharField(max_length=13, default="", verbose_name="RFC")
    nss = models.CharField(max_length=11, default="", verbose_name="NSS")
    id_oficial = EncryptedTextField(blank=True, null=True, verbose_name="ID Oficial (INE/Pasaporte)")
    
    nombre = models.CharField(max_length=100, default="", verbose_name="Nombre(s)")
    apellido_paterno = models.CharField(max_length=100, default="", verbose_name="Apellido Paterno")
    apellido_materno = models.CharField(max_length=100, default="", verbose_name="Apellido Materno")
    
    fecha_nacimiento = models.DateField(null=True, blank=True, verbose_name="Fecha de Nacimiento")
    genero = models.CharField(max_length=5, choices=GENERO_CHOICES, default='H', verbose_name="Género")
    nacionalidad = models.CharField(max_length=100, default="Mexicana", verbose_name="Nacionalidad")
    estado_civil = models.CharField(max_length=20, choices=ESTADO_CIVIL_CHOICES, default='soltero', verbose_name="Estado Civil")
    
    correo_personal = EncryptedTextField(default="", blank=True, verbose_name="Correo Personal")
    telefono_movil = EncryptedTextField(default="", blank=True, verbose_name="Teléfono Móvil")
    telefono_fijo = EncryptedTextField(blank=True, null=True, verbose_name="Teléfono Fijo")

    # Domicilio
    calle = EncryptedTextField(blank=True, null=True, verbose_name="Calle")
    num_ext = EncryptedTextField(blank=True, null=True, verbose_name="Número Exterior")
    num_int = EncryptedTextField(blank=True, null=True, verbose_name="Número Interior")
    colonia = EncryptedTextField(blank=True, null=True, verbose_name="Colonia")
    cp = EncryptedTextField(blank=True, null=True, verbose_name="Código Postal")
    ciudad = EncryptedTextField(blank=True, null=True, verbose_name="Ciudad")
    estado_dir = EncryptedTextField(blank=True, null=True, verbose_name="Estado")

    # 2. DATOS DE CONTROL Y ESTADO
    fecha_registro = models.DateTimeField(auto_now_add=True, verbose_name="Fecha de Registro")
    estado = models.CharField(max_length=20, choices=ESTADO_EMPLEADO_CHOICES, default='activo', verbose_name="Estado del Empleado")
    fecha_baja = models.DateField(null=True, blank=True, verbose_name="Fecha de Baja")
    motivo_baja = models.CharField(max_length=200, blank=True, null=True, verbose_name="Motivo de Baja")

    # 3. PUESTO Y CONTRATACIÓN
    contratista = models.ForeignKey('Contratista', on_delete=models.SET_NULL, null=True, blank=True, verbose_name="Contratista")
    contratistas = models.ManyToManyField('Contratista', blank=True, related_name='empleados_multiples', verbose_name="Contratistas")
    beneficiario = models.ForeignKey('Beneficiario', on_delete=models.SET_NULL, null=True, blank=True, verbose_name="Beneficiario")
    beneficiarios = models.ManyToManyField('Beneficiario', blank=True, related_name='empleados_multiples', verbose_name="Beneficiarios")
    fecha_ingreso = models.DateField(null=True, blank=True, verbose_name="Fecha de Ingreso")
    fecha_antiguedad = models.DateField(null=True, blank=True, verbose_name="Fecha de Antigüedad")
    fecha_expiracion = models.DateField(null=True, blank=True, verbose_name="Fecha de Expiración Contrato")
    tipo_contrato = models.CharField(max_length=20, choices=TIPO_CONTRATO_CHOICES, default='01', verbose_name="Tipo de Contrato")
    jornada = models.CharField(max_length=20, choices=JORNADA_CHOICES, default='diurna', verbose_name="Jornada")
    tipo_turno = models.ForeignKey('TipoTurno', on_delete=models.SET_NULL, null=True, blank=True, related_name='empleados', verbose_name="Tipo de Turno")
    tipo_regimen_sat = models.CharField(max_length=50, blank=True, null=True, verbose_name="Tipo Régimen (SAT)")
    jornada_sat = models.CharField(max_length=50, blank=True, null=True, verbose_name="Tipo Jornada (SAT)")
    antiguedad_sat = models.CharField(max_length=50, blank=True, null=True, verbose_name="Antigüedad (Texto/SAT)")
    periodicidad_pago_sat = models.CharField(max_length=50, blank=True, null=True, verbose_name="Periodicidad Pago (SAT)")
    puesto = models.CharField(max_length=100, default="", verbose_name="Puesto")
    departamento = models.CharField(max_length=100, default="", verbose_name="Departamento/Área")
    supervisor = models.CharField(max_length=150, blank=True, null=True, verbose_name="Supervisor Inmediato")
    supervisor_empleado = models.ForeignKey(
        'self',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='subordinados',
        verbose_name="Supervisor / Jefe Inmediato"
    )
    clave_ubicacion = models.CharField(max_length=100, blank=True, null=True, verbose_name="Clave de Ubicación")
    notas = models.TextField(blank=True, null=True, verbose_name="Notas")
    riesgo_trabajo = models.CharField(max_length=5, choices=RIESGO_TRABAJO_CHOICES, default='I', verbose_name="Riesgo de Trabajo")
    tipo_trabajador = models.CharField(max_length=20, choices=TIPO_TRABAJADOR_CHOICES, default='base', verbose_name="Tipo de Trabajador")

    # 4. DATOS SALARIALES
    sbc = models.DecimalField(max_digits=12, decimal_places=2, default=0, verbose_name="Salario Base de Cotización")
    sdi = models.DecimalField(max_digits=12, decimal_places=2, default=0, verbose_name="Salario Diario Integrado")
    salario_diario_ordinario = models.DecimalField(max_digits=12, decimal_places=2, default=0, verbose_name="Salario Diario Ordinario")
    unidad_monetaria = models.CharField(max_length=3, default='MXN', verbose_name="Moneda")
    forma_pago = models.CharField(max_length=20, choices=FORMA_PAGO_CHOICES, default='quincenal', verbose_name="Forma de Pago")
    clave_percepcion_sat = models.CharField(max_length=100, default='001', verbose_name="Clave Percepción SAT")
    tipo_salario = models.CharField(max_length=20, choices=TIPO_SALARIO_CHOICES, default='fijo', verbose_name="Tipo de Salario")

    # 5. BENEFICIOS
    registro_patronal = models.CharField(max_length=50, blank=True, null=True, verbose_name="Registro Patronal IMSS")
    num_infonavit = EncryptedTextField(blank=True, null=True, verbose_name="Número Infonavit")
    num_fonacot = EncryptedTextField(blank=True, null=True, verbose_name="Número FONACOT")
    fondo_ahorro = models.BooleanField(default=False, verbose_name="Fondo de Ahorro")
    porcentaje_fondo = models.DecimalField(max_digits=5, decimal_places=2, default=0, verbose_name="Porcentaje Fondo")
    caja_ahorro = models.BooleanField(default=False, verbose_name="Caja de Ahorro")

    # 6. DATOS BANCARIOS
    banco_nombre = models.CharField(max_length=100, blank=True, null=True, verbose_name="Banco")
    clabe = EncryptedTextField(blank=True, null=True, verbose_name="CLABE")
    num_cuenta = EncryptedTextField(blank=True, null=True, verbose_name="Número de Cuenta")
    tipo_cuenta = models.CharField(max_length=20, choices=TIPO_CUENTA_CHOICES, default='tarjeta', verbose_name="Tipo de Cuenta")
    tarjeta_nomina = models.BooleanField(default=False, verbose_name="Tarjeta de Nómina")
    num_tarjeta = EncryptedTextField(blank=True, null=True, verbose_name="Número de Tarjeta")

    # 7. DISPOSITIVO VINCULADO (CHECADOR)
    dispositivo_token = models.CharField(max_length=64, blank=True, null=True, verbose_name="Token de Dispositivo Vinculado")
    dispositivo_nombre = models.CharField(max_length=150, blank=True, null=True, verbose_name="Dispositivo Vinculado")
    dispositivo_vinculado_en = models.DateTimeField(blank=True, null=True, verbose_name="Fecha de Vinculación")

    # 8. PERFIL BIOMÉTRICO FACIAL (CHECADOR - FOTO ÚNICA DE REFERENCIA)
    foto_referencia = models.ImageField(
        upload_to=upload_to_empleado_foto_referencia,
        blank=True,
        null=True,
        verbose_name="Foto Facial de Referencia"
    )
    descriptor_facial = EncryptedJSONField(
        blank=True,
        null=True,
        verbose_name="Descriptor Facial (128-D)"
    )
    rostro_registrado_en = models.DateTimeField(
        blank=True,
        null=True,
        verbose_name="Fecha de Registro Facial"
    )
    consentimiento_biometrico_aceptado = models.BooleanField(
        default=False,
        verbose_name="Consentimiento Biométrico Aceptado"
    )
    consentimiento_biometrico_fecha = models.DateTimeField(
        blank=True,
        null=True,
        verbose_name="Fecha de Aceptación Biométrica"
    )
    consentimiento_biometrico_ip = models.GenericIPAddressField(
        blank=True,
        null=True,
        verbose_name="IP de Aceptación Biométrica"
    )
    consentimiento_biometrico_user_agent = models.CharField(
        max_length=255,
        blank=True,
        null=True,
        verbose_name="Dispositivo / Navegador de Aceptación Biométrica"
    )
    consentimiento_biometrico_version = models.CharField(
        max_length=30,
        blank=True,
        default='',
        verbose_name="Versión del Aviso Biométrico"
    )
    consentimiento_biometrico_texto = models.TextField(
        blank=True,
        default='',
        verbose_name="Texto del Aviso de Privacidad Aceptado"
    )

    def __str__(self):
        return f"{self.num_empleado} - {self.nombre} {self.apellido_paterno}"

    @property
    def contratista_display(self):
        cts = list(self.contratistas.all())
        if len(cts) > 1:
            return "Varios"
        if len(cts) == 1:
            return cts[0].nombre_razon_social
        if self.contratista_id and self.contratista:
            return self.contratista.nombre_razon_social
        return "--"

    @property
    def beneficiario_display(self):
        bens = list(self.beneficiarios.all())
        if len(bens) > 1:
            return "Varios"
        if len(bens) == 1:
            return bens[0].nombre_razon_social
        if self.beneficiario_id and self.beneficiario:
            return self.beneficiario.nombre_razon_social
        return "--"

    @property
    def clave_ubicacion_display(self):
        bens = list(self.beneficiarios.all())
        if len(bens) > 1:
            claves = []
            for b in bens:
                c = (b.clave or '').strip()
                if c and c not in claves:
                    claves.append(c)
            if len(claves) > 1:
                return ", ".join(claves[:3]) + ("..." if len(claves) > 3 else "")
            return "Varias"
        return self.clave_ubicacion or "--"

    class Meta:
        verbose_name = "Empleado"
        verbose_name_plural = "Empleados"

def calcular_inicio_cuatrimestre(fecha):
    """Retorna la fecha de inicio del cuatrimestre para la fecha dada (01/01, 01/05 o 01/09)."""
    if not fecha: return None
    import datetime
    if isinstance(fecha, str):
        for fmt in ('%Y-%m-%d', '%d/%m/%Y'):
            try:
                fecha = datetime.datetime.strptime(fecha.strip(), fmt).date()
                break
            except ValueError: pass
    y = fecha.year; m = fecha.month
    if m <= 4: return datetime.date(y, 1, 1)
    elif m <= 8: return datetime.date(y, 5, 1)
    else: return datetime.date(y, 9, 1)

def calcular_fin_cuatrimestre(fecha):
    """Retorna la fecha de fin del cuatrimestre para la fecha dada (30/04, 31/08 o 31/12)."""
    if not fecha: return None
    import datetime
    if isinstance(fecha, str):
        for fmt in ('%Y-%m-%d', '%d/%m/%Y'):
            try:
                fecha = datetime.datetime.strptime(fecha.strip(), fmt).date()
                break
            except ValueError: pass
    y = fecha.year; m = fecha.month
    if m <= 4: return datetime.date(y, 4, 30)
    elif m <= 8: return datetime.date(y, 8, 31)
    else: return datetime.date(y, 12, 31)

def calcular_siguiente_cuatrimestre(fecha_ref):
    """Retorna (inicio_siguiente, fin_siguiente) del cuatrimestre posterior a la fecha de referencia."""
    import datetime
    if isinstance(fecha_ref, str):
        for fmt in ('%Y-%m-%d', '%d/%m/%Y'):
            try:
                fecha_ref = datetime.datetime.strptime(fecha_ref.strip(), fmt).date()
                break
            except ValueError: pass
    if not fecha_ref: fecha_ref = datetime.date.today()
    y = fecha_ref.year; m = fecha_ref.month
    if m <= 4: return datetime.date(y, 5, 1), datetime.date(y, 8, 31)
    elif m <= 8: return datetime.date(y, 9, 1), datetime.date(y, 12, 31)
    else: return datetime.date(y + 1, 1, 1), datetime.date(y + 1, 4, 30)

class Contrato(models.Model):
    TIPO_CHOICES = Empleado.TIPO_CONTRATO_CHOICES
    ESTADO_CHOICES = [
        ('vigente', 'Vigente'),
        ('vencido', 'Vencido'),
        ('suspendido', 'Suspendido'),
        ('cancelado', 'Cancelado'),
        ('cerrado', 'Cerrado'),
    ]

    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, verbose_name="Empresa")
    sucursal = models.ForeignKey('preferencias.Sucursal', on_delete=models.SET_NULL, null=True, blank=True, verbose_name="Sucursal")
    creado_por = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='contratos_creados', verbose_name="Creado por")

    # 1. Colaboradores, Organización y Contratante
    empleados = models.ManyToManyField(Empleado, related_name='contratos_asignados', verbose_name="Colaboradores")
    contratista = models.ForeignKey('Contratista', on_delete=models.SET_NULL, null=True, blank=True, verbose_name="Contratista")
    beneficiario = models.ForeignKey('Beneficiario', on_delete=models.SET_NULL, null=True, blank=True, verbose_name="Beneficiario")

    # 2. Datos Generales de Contrato
    folio = models.CharField(max_length=100, blank=True, null=True, verbose_name="Folio de Contrato")
    tipo_contrato = models.CharField(max_length=20, choices=TIPO_CHOICES, default='01', verbose_name="Tipo de Contrato")
    objeto_contrato = models.TextField(blank=True, null=True, verbose_name="Objeto del Contrato")
    monto_contrato = models.DecimalField(max_digits=15, decimal_places=2, default=0, verbose_name="Monto del Contrato")

    # Vigencia
    fecha_inicio = models.DateField(verbose_name="Fecha de Inicio")
    fecha_fin = models.DateField(null=True, blank=True, verbose_name="Fecha de Término")
    vigencia_contrato = models.DateField(null=True, blank=True, verbose_name="Vigencia de Contrato")

    num_estimado_trabajadores = models.IntegerField(default=0, verbose_name="Número Estimado de Trabajadores")

    version = models.CharField(max_length=20, default='1', verbose_name="Versión")
    estado_vigencia = models.CharField(max_length=20, choices=[('vigente', 'Vigente'), ('vencido', 'Vencido'), ('cerrado', 'Cerrado')], default='vigente', verbose_name="Estado de Vigencia")
    estado_periodicidad = models.CharField(max_length=20, choices=[('vigente', 'Vigente'), ('cerrado', 'Cerrado')], default='vigente', verbose_name="Estado de Periodicidad")
    estado = models.CharField(max_length=20, choices=ESTADO_CHOICES, default='vigente', verbose_name="Estado")
    notas = models.TextField(blank=True, null=True, verbose_name="Notas/Observaciones")

    fecha_registro = models.DateTimeField(auto_now_add=True)

    def save(self, *args, **kwargs):
        # Auto-calcular 'estado_vigencia' y 'estado_periodicidad' de forma independiente en base a sus respectivas fechas
        import datetime
        
        def parse_date_safely(val):
            if not val:
                return None
            if isinstance(val, str):
                val_clean = val.strip()
                if not val_clean:
                    return None
                for fmt in ('%Y-%m-%d', '%d/%m/%Y', '%Y-%m-%d %H:%M:%S'):
                    try:
                        return datetime.datetime.strptime(val_clean, fmt).date()
                    except ValueError:
                        continue
            return val

        self.fecha_inicio = parse_date_safely(self.fecha_inicio)
        self.fecha_fin = parse_date_safely(self.fecha_fin)
        self.vigencia_contrato = parse_date_safely(self.vigencia_contrato)

        # Regla de Cuatrimestres: si no se especifica fecha_fin, se cierra al término del cuatrimestre de inicio
        if self.fecha_inicio and not self.fecha_fin:
            self.fecha_fin = calcular_fin_cuatrimestre(self.fecha_inicio)

        # Si no se especifica vigencia global de contrato, default al 31 de diciembre del año
        if self.fecha_inicio and not self.vigencia_contrato:
            self.vigencia_contrato = datetime.date(self.fecha_inicio.year, 12, 31)

        today = datetime.date.today()
        
        # 1. Vigencia global (Vigencia de contrato)
        if self.vigencia_contrato and self.vigencia_contrato < today:
            self.estado_vigencia = 'vencido'
        else:
            self.estado_vigencia = 'vigente'

        # 2. Periodicidad individual (Fecha de término)
        if self.fecha_fin and self.fecha_fin < today:
            self.estado_periodicidad = 'cerrado'
        else:
            self.estado_periodicidad = 'vigente'

        # Sincronizar el campo 'estado' legado para mantener compatibilidad (Precedencia: vencido > cerrado > vigente)
        if self.estado_vigencia == 'vencido':
            self.estado = 'vencido'
        elif self.estado_periodicidad == 'cerrado' or self.estado_vigencia == 'cerrado':
            self.estado = 'cerrado'
        else:
            self.estado = 'vigente'

        super().save(*args, **kwargs)

        # 3. Auto-secuenciar Versión cronológicamente y cerrar versiones anteriores automáticamente
        if self.folio:
            contratos_folio = Contrato.objects.filter(
                empresa=self.empresa,
                contratista=self.contratista,
                folio__iexact=self.folio.strip()
            ).order_by('fecha_inicio')
            
            total_contratos = len(contratos_folio)
            for idx, con in enumerate(contratos_folio, start=1):
                version_str = str(idx)
                is_latest = (idx == total_contratos)
                
                # Calcular vigencia para esta versión (Regla 3: Vencido si ya pasó la fecha de vigencia, sin importar la versión)
                if con.vigencia_contrato and con.vigencia_contrato < today:
                    est_vig = 'vencido'
                elif not is_latest:
                    est_vig = 'cerrado'
                else:
                    est_vig = 'vigente'
                    
                # Calcular periodicidad: si no es la última versión, se cierra automáticamente
                if not is_latest:
                    est_per = 'cerrado'
                else:
                    if con.fecha_fin and con.fecha_fin < today:
                        est_per = 'cerrado'
                    else:
                        est_per = 'vigente'
                        
                # Sincronizar el campo legacy 'estado' (Vencido tiene máxima precedencia)
                if est_vig == 'vencido':
                    est_legacy = 'vencido'
                elif est_per == 'cerrado' or est_vig == 'cerrado':
                    est_legacy = 'cerrado'
                else:
                    est_legacy = 'vigente'
                    
                Contrato.objects.filter(id=con.id).update(
                    version=version_str,
                    estado_vigencia=est_vig,
                    estado_periodicidad=est_per,
                    estado=est_legacy
                )
                
                if con.id == self.id:
                    self.version = version_str
                    self.estado_vigencia = est_vig
                    self.estado_periodicidad = est_per
                    self.estado = est_legacy

    def crear_siguiente_version(self, fecha_inicio=None, fecha_fin=None, user=None, monto=None, num_estimado_trabajadores=None):
        """
        Crea la siguiente versión consecutiva de este contrato para un nuevo periodo cuatrimestral cerrado.
        Hereda los datos marco (folio, contratista, beneficiario, objeto, monto, vigencia marco)
        y activa la auto-secuenciación y cierre de versiones previas.
        """
        import datetime
        if not fecha_inicio or not fecha_fin:
            sug_ini, sug_fin = calcular_siguiente_cuatrimestre(self.fecha_fin or self.fecha_inicio)
            if not fecha_inicio:
                fecha_inicio = sug_ini
            if not fecha_fin:
                fecha_fin = calcular_fin_cuatrimestre(fecha_inicio)
        else:
            if not fecha_fin:
                fecha_fin = calcular_fin_cuatrimestre(fecha_inicio)

        siguiente = Contrato.objects.create(
            empresa=self.empresa,
            sucursal=self.sucursal,
            contratista=self.contratista,
            beneficiario=self.beneficiario,
            folio=self.folio,
            tipo_contrato=self.tipo_contrato,
            objeto_contrato=self.objeto_contrato,
            monto_contrato=monto if monto is not None else self.monto_contrato,
            vigencia_contrato=self.vigencia_contrato,
            fecha_inicio=fecha_inicio,
            fecha_fin=fecha_fin,
            num_estimado_trabajadores=num_estimado_trabajadores if num_estimado_trabajadores is not None else self.num_estimado_trabajadores,
            notas=f"Versión consecutiva generada a partir de {self.folio} (v{self.version})",
            creado_por=user or self.creado_por
        )
        return siguiente

    def __str__(self):
        return f"{self.folio or 'S/F'} - {self.beneficiario or 'Sin beneficiario'}"

    class Meta:
        verbose_name = "Contrato"
        verbose_name_plural = "Contratos"

class Contratista(models.Model):
    REGIMEN_FISCAL_CHOICES = [
        ('601', '601 - REGIMEN GENERAL DE LEY PERSONAS MORALES'),
        ('602', '602 - RÉGIMEN SIMPLIFICADO DE LEY PERSONAS MORALES'),
        ('603', '603 - PERSONAS MORALES CON FINES NO LUCRATIVOS'),
        ('604', '604 - RÉGIMEN DE PEQUEÑOS CONTRIBUYENTES'),
        ('605', '605 - RÉGIMEN DE SUELDOS Y SALARIOS E INGRESOS ASIMILADOS A SALARIOS'),
        ('606', '606 - RÉGIMEN DE ARRENDAMIENTO'),
        ('607', '607 - RÉGIMEN DE ENAJENACIÓN O ADQUISICIÓN DE BIENES'),
        ('608', '608 - RÉGIMEN DE LOS DEMÁS INGRESOS'),
        ('609', '609 - RÉGIMEN DE CONSOLIDACIÓN'),
        ('610', '610 - RÉGIMEN RESIDENTES EN EL EXTRANJERO SIN ESTABLECIMIENTO PERMANENTE EN MÉXICO'),
        ('611', '611 - RÉGIMEN DE INGRESOS POR DIVIDENDOS (SOCIOS Y ACCIONISTAS)'),
        ('612', '612 - RÉGIMEN DE LAS PERSONAS FÍSICAS CON ACTIVIDADES EMPRESARIALES Y PROFESIONALES'),
        ('613', '613 - RÉGIMEN INTERMEDIO DE LAS PERSONAS FÍSICAS CON ACTIVIDADES EMPRESARIALES'),
        ('614', '614 - RÉGIMEN DE LOS INGRESOS POR INTERESES'),
        ('615', '615 - RÉGIMEN DE LOS INGRESOS POR OBTENCIÓN DE PREMIOS'),
        ('616', '616 - SIN OBLIGACIONES FISCALES'),
        ('617', '617 - PEMEX'),
        ('618', '618 - RÉGIMEN SIMPLIFICADO DE LEY PERSONAS FÍSICAS'),
        ('619', '619 - INGRESOS POR LA OBTENCIÓN DE PRÉSTAMOS'),
        ('620', '620 - SOCIEDADES COOPERATIVAS DE PRODUCCIÓN QUE OPTAN POR DIFERIR SUS INGRESOS.'),
        ('621', '621 - RÉGIMEN DE INCORPORACIÓN FISCAL'),
        ('622', '622 - RÉGIMEN DE ACTIVIDADES AGRÍCOLAS, GANADERAS, SILVÍCOLAS Y PESQUERAS PM'),
        ('623', '623 - RÉGIMEN DE OPCIONAL PARA GRUPOS DE SOCIEDADES'),
        ('624', '624 - RÉGIMEN DE LOS COORDINADOS'),
        ('625', '625 - RÉGIMEN DE LAS ACTIVIDADES EMPRESARIALES CON INGRESOS A TRAVÉS DE PLATAFORMAS TECNOLÓGICAS.'),
        ('626', '626 - RÉGIMEN SIMPLIFICADO DE CONFIANZA'),
    ]

    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, verbose_name="Empresa")
    sucursal = models.ForeignKey('preferencias.Sucursal', on_delete=models.SET_NULL, null=True, blank=True, verbose_name="Sucursal")
    creado_por = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='contratistas_creados', verbose_name="Creado por")
    
    # Datos Identificación
    clave = models.CharField(max_length=50, blank=True, null=True, verbose_name="Clave")
    rfc = models.CharField(max_length=13, verbose_name="RFC")
    nombre_razon_social = models.CharField(max_length=200, verbose_name="Nombre / Razón Social")
    regimen = models.CharField(max_length=3, choices=REGIMEN_FISCAL_CHOICES, blank=True, null=True, verbose_name="Régimen Fiscal")
    correo = models.EmailField(verbose_name="Correo Electrónico")
    telefono = models.CharField(max_length=20, blank=True, null=True, verbose_name="Teléfono")
    registro_patronal = models.CharField(max_length=50, blank=True, null=True, verbose_name="Registro Patronal")
    
    # Dirección
    calle = models.CharField(max_length=200, blank=True, null=True, verbose_name="Calle")
    num_ext = models.CharField(max_length=50, blank=True, null=True, verbose_name="Núm. Ext.")
    num_int = models.CharField(max_length=50, blank=True, null=True, verbose_name="Núm. Int.")
    entre_calle = models.CharField(max_length=150, blank=True, null=True, verbose_name="Entre calle")
    y_calle = models.CharField(max_length=150, blank=True, null=True, verbose_name="y calle")
    colonia = models.CharField(max_length=150, blank=True, null=True, verbose_name="Colonia")
    cp = models.CharField(max_length=10, blank=True, null=True, verbose_name="Código Postal")
    municipio_alcaldia = models.CharField(max_length=150, blank=True, null=True, verbose_name="Municipio / Alcaldía")
    entidad_federativa = models.CharField(max_length=100, blank=True, null=True, verbose_name="Entidad Federativa")
    
    # Representación y Legal
    representante_legal = models.CharField(max_length=200, blank=True, null=True, verbose_name="Representante Legal")
    administrador_unico = models.CharField(max_length=200, blank=True, null=True, verbose_name="Administrador Único")
    
    # Información Notarial
    num_escritura = models.CharField(max_length=100, blank=True, null=True, verbose_name="Núm. de Escritura")
    nombre_notario_publico = models.CharField(max_length=200, blank=True, null=True, verbose_name="Nombre Notario Público")
    num_notario_publico = models.CharField(max_length=50, blank=True, null=True, verbose_name="Número de Notario Público")
    fecha_escritura_publica = models.DateField(null=True, blank=True, verbose_name="Fecha de Escritura Pública")
    folio_mercantil = models.CharField(max_length=100, blank=True, null=True, verbose_name="Folio Mercantil")
    
    # Otros Registros
    numero_stps = models.CharField(max_length=100, blank=True, null=True, verbose_name="Número STPS")
    
    fecha_registro = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.rfc} - {self.nombre_razon_social}"

    class Meta:
        verbose_name = "Contratista"
        verbose_name_plural = "Contratistas"

class Beneficiario(models.Model):
    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, verbose_name="Empresa")
    sucursal = models.ForeignKey('preferencias.Sucursal', on_delete=models.SET_NULL, null=True, blank=True, verbose_name="Sucursal")
    creado_por = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='beneficiarios_creados', verbose_name="Creado por")
    
    # Datos Identificación
    clave = models.CharField(max_length=50, blank=True, null=True, verbose_name="Clave")
    rfc = models.CharField(max_length=13, verbose_name="RFC")
    nombre_razon_social = models.CharField(max_length=200, verbose_name="Nombre / Razón Social")
    objeto_contrato = models.TextField(blank=True, null=True, verbose_name="Objeto del Contrato")
    registro_patronal = models.CharField(max_length=50, blank=True, null=True, verbose_name="Registro Patronal")
    
    # Dirección
    calle = models.CharField(max_length=200, blank=True, null=True, verbose_name="Calle")
    num_ext = models.CharField(max_length=50, blank=True, null=True, verbose_name="Núm. Ext.")
    num_int = models.CharField(max_length=50, blank=True, null=True, verbose_name="Núm. Int.")
    entre_calle = models.CharField(max_length=150, blank=True, null=True, verbose_name="Entre calle")
    y_calle = models.CharField(max_length=150, blank=True, null=True, verbose_name="y calle")
    colonia = models.CharField(max_length=150, blank=True, null=True, verbose_name="Colonia")
    cp = models.CharField(max_length=10, blank=True, null=True, verbose_name="Código Postal")
    municipio_alcaldia = models.CharField(max_length=150, blank=True, null=True, verbose_name="Municipio o Alcaldía")
    entidad_federativa = models.CharField(max_length=100, blank=True, null=True, verbose_name="Entidad Federativa")
    
    # Contacto
    correo = models.EmailField(verbose_name="Correo Electrónico")
    telefono = models.CharField(max_length=20, blank=True, null=True, verbose_name="Teléfono")
    
    usuario = models.OneToOneField(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='beneficiario', verbose_name="Usuario de Acceso")
    fecha_registro = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.rfc} - {self.nombre_razon_social}"

    class Meta:
        verbose_name = "Beneficiario"
        verbose_name_plural = "Beneficiarios"

CATALOGO_DOCUMENTOS_EXPEDIENTE = [
    {
        'codigo': 'REPSE_VIGENTE',
        'nombre': 'Constancia/registro REPSE vigente (PDF)',
        'periodo': 'mensual',
        'num_periodos': 12,
        'badge': 'Mensual',
        'formato': 'pdf',
    },
    {
        'codigo': 'CONTRATO_PRESTACION',
        'nombre': 'Contrato de prestación de servicios especializados (PDF)',
        'periodo': 'unica_ocasion',
        'num_periodos': 1,
        'badge': 'Única ocasión',
        'formato': 'pdf',
    },
    {
        'codigo': 'REPORTE_TRABAJADORES',
        'nombre': 'Reporte de trabajadores asignados al servicio especializado (EXCEL)',
        'periodo': 'mensual',
        'num_periodos': 12,
        'badge': 'Mensual',
        'formato': 'excel',
    },
    {
        'codigo': 'XML_NOMINA_COLABORADORES',
        'nombre': 'XML De Nomina de colaboradores asignados (ZIP)',
        'periodo': 'mensual',
        'num_periodos': 12,
        'badge': 'Mensual',
        'formato': 'zip',
    },
    {
        'codigo': 'RECIBO_NOMINA_COLABORADORES',
        'nombre': 'Recibo de Nomina de colaboradores asignados (ZIP)',
        'periodo': 'mensual',
        'num_periodos': 12,
        'badge': 'Mensual',
        'formato': 'zip',
    },
    {
        'codigo': 'OPINION_SAT',
        'nombre': 'Opinión de cumplimiento SAT (PDF)',
        'periodo': 'mensual',
        'num_periodos': 12,
        'badge': 'Mensual',
        'formato': 'pdf',
    },
    {
        'codigo': 'OPINION_IMSS',
        'nombre': 'Opinión de cumplimiento IMSS (PDF)',
        'periodo': 'mensual',
        'num_periodos': 12,
        'badge': 'Mensual',
        'formato': 'pdf',
    },
    {
        'codigo': 'OPINION_INFONAVIT',
        'nombre': 'Opinión de cumplimiento INFONAVIT (PDF)',
        'periodo': 'mensual',
        'num_periodos': 12,
        'badge': 'Mensual',
        'formato': 'pdf',
    },
    {
        'codigo': 'SITUACION_FISCAL_SAT',
        'nombre': 'Constancia De Situación Fiscal SAT (PDF)',
        'periodo': 'mensual',
        'num_periodos': 12,
        'badge': 'Mensual',
        'formato': 'pdf',
    },
    {
        'codigo': 'CEDULA_CUOTAS_MENSUALES',
        'nombre': 'Cédula De Cuotas Sociales Mensuales (PDF)',
        'periodo': 'mensual',
        'num_periodos': 12,
        'badge': 'Mensual',
        'formato': 'pdf',
    },
    {
        'codigo': 'CEDULA_CUOTAS_BIMESTRALES',
        'nombre': 'Cédula De Cuotas Sociales Bimestrales (PDF)',
        'periodo': 'bimestral',
        'num_periodos': 6,
        'badge': 'Bimestral',
        'formato': 'pdf',
    },
    {
        'codigo': 'RESUMEN_LIQUIDACION',
        'nombre': 'Resumen De Liquidación (PDF)',
        'periodo': 'mensual',
        'num_periodos': 12,
        'badge': 'Mensual',
        'formato': 'pdf',
    },
    {
        'codigo': 'PAGO_SIPARE_MENSUAL',
        'nombre': 'Comprobante de pago SIPARE Mensual (PDF)',
        'periodo': 'mensual',
        'num_periodos': 12,
        'badge': 'Mensual',
        'formato': 'pdf',
    },
    {
        'codigo': 'ACUSE_SISUB_CUATRIMESTRAL',
        'nombre': 'Acuse de Presentación Informativa cuatrimestral SISUB (PDF)',
        'periodo': 'cuatrimestral',
        'num_periodos': 3,
        'badge': 'Cuatrimestral',
        'formato': 'pdf',
    },
    {
        'codigo': 'ACUSE_ICSOE_CUATRIMESTRAL',
        'nombre': 'Acuse de Presentación Informativa cuatrimestral ICSOE (PDF)',
        'periodo': 'cuatrimestral',
        'num_periodos': 3,
        'badge': 'Cuatrimestral',
        'formato': 'pdf',
    },
    {
        'codigo': 'DECLARACION_ISR_RETENCIONES',
        'nombre': 'Detalle De Declaración Provisional O Definitiva De Impuestos Federales ISR (Retenciones Por Salario) (PDF)',
        'periodo': 'mensual',
        'num_periodos': 12,
        'badge': 'Mensual',
        'formato': 'pdf',
    },
    {
        'codigo': 'DECLARACION_IVA_DEFINITIVA',
        'nombre': 'Detalle De Declaración Definitiva De Impuestos Federales IVA (PDF)',
        'periodo': 'mensual',
        'num_periodos': 12,
        'badge': 'Mensual',
        'formato': 'pdf',
    },
    {
        'codigo': 'ACUSE_DECLARACION_IVA_DEFINITIVA',
        'nombre': 'Acuse De Recibo Declaración Definitiva De Impuestos Federales IVA (PDF)',
        'periodo': 'mensual',
        'num_periodos': 12,
        'badge': 'Mensual',
        'formato': 'pdf',
    },
    {
        'codigo': 'ACUSE_DECLARACION_ISR_RETENCIONES',
        'nombre': 'Acuse De Recibo Declaración Provisional O Definitiva De Impuestos Federales ISR (Retenciones Por Salario) (PDF)',
        'periodo': 'mensual',
        'num_periodos': 12,
        'badge': 'Mensual',
        'formato': 'pdf',
    },
    {
        'codigo': 'ACUSE_PAGO_IVA',
        'nombre': 'Acuse de Pagos De Contribuciones Federales IVA (PDF)',
        'periodo': 'mensual',
        'num_periodos': 12,
        'badge': 'Mensual',
        'formato': 'pdf',
    },
    {
        'codigo': 'ACUSE_PAGO_ISR',
        'nombre': 'Acuse De Pagos De Contribuciones Federales ISR (Retenciones Por Salario) (PDF)',
        'periodo': 'mensual',
        'num_periodos': 12,
        'badge': 'Mensual',
        'formato': 'pdf',
    },
    {
        'codigo': 'EVIDENCIA_SERVICIO_FOTOS',
        'nombre': 'Evidencia del servicio especializado realizado Fotos Jpg (ZIP)',
        'periodo': 'mensual',
        'num_periodos': 12,
        'badge': 'Mensual',
        'formato': 'zip',
    },
]

class DocumentacionBeneficiario(models.Model):
    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, verbose_name="Empresa")
    beneficiario = models.ForeignKey(Beneficiario, on_delete=models.CASCADE, related_name='documentos', verbose_name="Beneficiario")
    
    CATALOGO_DOCUMENTOS = CATALOGO_DOCUMENTOS_EXPEDIENTE
    NOMBRE_DOC_CHOICES = [(d['codigo'], d['nombre']) for d in CATALOGO_DOCUMENTOS]
    
    STATUS_DOC_CHOICES = [
        ('revision', 'En Revisión'),
        ('aprobado', 'Aprobado'),
        ('rechazado', 'Rechazado'),
    ]
    
    nombre_documento = models.CharField(max_length=60, choices=NOMBRE_DOC_CHOICES, verbose_name="Nombre del Documento")
    archivo = models.FileField(storage=protected_storage, upload_to=upload_to_beneficiario_doc, verbose_name="Archivo")
    mes = models.PositiveIntegerField(verbose_name="Mes/Periodo (1-12)")
    anio = models.PositiveIntegerField(verbose_name="Año")
    fecha_subida = models.DateTimeField(auto_now_add=True)
    estatus = models.CharField(max_length=20, choices=STATUS_DOC_CHOICES, default='revision', verbose_name="Estatus")
    comentario_rechazo = models.TextField(blank=True, null=True, verbose_name="Comentario de Rechazo")

    def __str__(self):
        return f"{self.beneficiario.nombre_razon_social} - {self.nombre_documento} ({self.mes}/{self.anio})"

    class Meta:
        verbose_name = "Documentación de Beneficiario"
        verbose_name_plural = "Documentación de Beneficiarios"
        unique_together = ('beneficiario', 'nombre_documento', 'mes', 'anio')

# SECCIÓN DE SEÑALES PARA LIMPIEZA DE DISCO Y GESTIÓN POR EMPRESA
from django.db.models.signals import post_delete
from django.dispatch import receiver

@receiver(post_delete, sender=DocumentacionBeneficiario)
def eliminar_archivo_fisico_beneficiario(sender, instance, **kwargs):
    """Elimina el archivo del servidor cuando se borra el registro de la BD"""
    if instance.archivo:
        if os.path.isfile(instance.archivo.path):
            os.remove(instance.archivo.path)

class ImportacionSUA(models.Model):
    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, verbose_name="Empresa")
    sucursal = models.ForeignKey('preferencias.Sucursal', on_delete=models.SET_NULL, null=True, blank=True, verbose_name="Sucursal")
    creado_por = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='sua_creados', verbose_name="Creado por")
    
    # 1.1 Sección Empresa
    registro_patronal = models.CharField(max_length=100, blank=True, null=True)
    rfc_empresa = models.CharField(max_length=50, blank=True, null=True)
    nombre_razon_social = models.TextField(blank=True, null=True)
    actividad = models.TextField(blank=True, null=True)
    domicilio = models.TextField(blank=True, null=True)
    cp = models.CharField(max_length=50, blank=True, null=True)
    entidad = models.TextField(blank=True, null=True)

    # 1.2 Sección Seguro Social
    area_geografica = models.TextField(blank=True, null=True)
    delegacion_imss = models.TextField(blank=True, null=True)
    subdelegacion_imss = models.TextField(blank=True, null=True)
    municipio_alcaldia = models.TextField(blank=True, null=True)
    prima_rt = models.TextField(blank=True, null=True, verbose_name="Aportación Patronal / Prima RT")

    periodo = models.CharField(max_length=150, verbose_name="Periodo del Reporte")
    tipo = models.CharField(max_length=20, choices=[('mensual', 'Mensual'), ('bimestral', 'Bimestral')], default='mensual')
    fecha_importacion = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"Importación {self.periodo} - {self.nombre_razon_social}"

    @property
    def total_trabajadores_unicos(self):
        return self.trabajadores.values('nss').distinct().count()

    class Meta:
        verbose_name = "Importación SUA"
        verbose_name_plural = "Importaciones SUA"

class TrabajadorSUA(models.Model):
    importacion = models.ForeignKey(ImportacionSUA, on_delete=models.CASCADE, related_name='trabajadores')
    
    # Línea 1
    nss = models.CharField(max_length=20)
    nombre = models.CharField(max_length=255)
    rfc_curp = models.CharField(max_length=50, blank=True, null=True)
    clave_ubicacion = models.CharField(max_length=50, blank=True, null=True)
    
    # Línea 2 (General / RCV)
    clave_mov = models.CharField(max_length=50, blank=True, null=True)
    fecha_mov = models.CharField(max_length=20, blank=True, null=True)
    dias = models.IntegerField(default=0)
    sdi = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    
    # Detalle Cuotas
    licencias = models.IntegerField(default=0)
    incapacidades = models.IntegerField(default=0)
    ausentismos = models.IntegerField(default=0)
    
    # RCV (Para Bimestral)
    retiro = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    patronal = models.DecimalField(max_digits=12, decimal_places=2, default=0, verbose_name="Patronal / Cesantía Pat.")
    obrera = models.DecimalField(max_digits=12, decimal_places=2, default=0, verbose_name="Obrera / Cesantía Obr.")
    subtotal = models.DecimalField(max_digits=12, decimal_places=2, default=0, verbose_name="Subtotal / Suma RCV")
    
    # IMSS Mensual (Nuevos campos)
    cuota_fija = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    excedente_patronal = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    excedente_obrera = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    prestaciones_dinero_patronal = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    prestaciones_dinero_obrera = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    gastos_medicos_patronal = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    gastos_medicos_obrera = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    riesgo_trabajo_cuota = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    invalidez_vida_patronal = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    invalidez_vida_obrera = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    guarderias_ps = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    # Reutilizamos patronal, obrera y subtotal para los totales de la línea mensual si es necesario, 
    # o creamos campos específicos para evitar confusión con RCV.
    imss_patronal = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    imss_obrera = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    imss_subtotal = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    
    # Infonavit (Bimestral)
    aportacion_patronal = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    tipo_valor_infonavit = models.CharField(max_length=20, blank=True, null=True, verbose_name="% o $ o FD")
    amortizacion = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    suma_infonavit = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    cred_vivienda = models.CharField(max_length=50, blank=True, null=True)
    tipo_mov_credito = models.CharField(max_length=50, blank=True, null=True)
    fecha_mov_credito = models.CharField(max_length=20, blank=True, null=True)
    
    # Totales
    total_general = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    
    # Línea 3 (Opcional)
    baja_fecha = models.CharField(max_length=20, blank=True, null=True)
    baja_clave = models.CharField(max_length=50, blank=True, null=True)

    def __str__(self):
        return f"{self.nss} - {self.nombre}"


class FechaTrabajoContrato(models.Model):
    """Registra las fechas de trabajo realizado por colaborador dentro de un contrato (ej. vía Cargador Masivo SUA)."""
    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, verbose_name="Empresa")
    contrato = models.ForeignKey(Contrato, on_delete=models.CASCADE, related_name='fechas_trabajo', verbose_name="Contrato")
    empleado = models.ForeignKey(Empleado, on_delete=models.CASCADE, related_name='fechas_trabajo_contratos', verbose_name="Colaborador")
    beneficiario = models.ForeignKey('Beneficiario', on_delete=models.SET_NULL, null=True, blank=True, verbose_name="Beneficiario")
    importacion_sua = models.ForeignKey('ImportacionSUA', on_delete=models.SET_NULL, null=True, blank=True, related_name='fechas_trabajo', verbose_name="Cédula SUA")
    fecha_trabajo = models.DateField(verbose_name="Fecha de Trabajo Realizado")
    creado_por = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, verbose_name="Creado por")
    fecha_registro = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Fecha de Trabajo en Contrato"
        verbose_name_plural = "Fechas de Trabajo en Contratos"
        unique_together = ('contrato', 'empleado', 'fecha_trabajo')
        ordering = ['fecha_trabajo', 'empleado_id']

    def __str__(self):
        return f"{self.contrato} - {self.empleado} ({self.fecha_trabajo})"

    class Meta:
        verbose_name = "Trabajador SUA"
        verbose_name_plural = "Trabajadores SUA"


class Nomina(models.Model):
    TIPO_NOMINA_CHOICES = [
        ('O', 'O - Nómina ordinaria'),
        ('E', 'E - Nómina extraordinaria'),
    ]

    ESTADO_NOMINA_CHOICES = [
        ('vigente', 'Vigente'),
        ('cancelado', 'Cancelado'),
    ]

    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, verbose_name="Empresa")
    empleado = models.ForeignKey(Empleado, on_delete=models.SET_NULL, null=True, blank=True, verbose_name="Empleado", related_name="nominas")
    sucursal = models.ForeignKey('preferencias.Sucursal', on_delete=models.SET_NULL, null=True, blank=True, verbose_name="Sucursal")
    creado_por = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='nominas_creadas', verbose_name="Creado por")
    estado = models.CharField(max_length=20, choices=ESTADO_NOMINA_CHOICES, default='vigente', verbose_name="Estado")

    # 1. Datos de timbrado
    periodo = models.CharField(max_length=100, verbose_name="Periodo")
    uso_cfdi = models.CharField(max_length=255, default="CN01", verbose_name="Uso de CFDI")
    uuid = models.CharField(max_length=36, blank=True, null=True, verbose_name="UUID")
    tipo_nomina = models.CharField(max_length=1, choices=TIPO_NOMINA_CHOICES, default='O', verbose_name="Tipo de Nómina")
    serie = models.CharField(max_length=20, blank=True, null=True, verbose_name="Serie")
    folio = models.CharField(max_length=20, blank=True, null=True, verbose_name="Folio")
    fecha_emision = models.DateTimeField(null=True, blank=True, verbose_name="Fecha de Emisión")
    fecha_certificacion = models.DateTimeField(null=True, blank=True, verbose_name="Fecha Certificación")
    fecha_pago = models.DateField(null=True, blank=True, verbose_name="Fecha Pago")
    fecha_inicial_pago = models.DateField(null=True, blank=True, verbose_name="Fecha Inicial Pago")
    fecha_final_pago = models.DateField(null=True, blank=True, verbose_name="Fecha Final Pago")
    dias_pagados = models.DecimalField(max_digits=10, decimal_places=2, default=0, verbose_name="Días Pagados")

    # 2. Datos del trabajador
    rfc = models.CharField(max_length=13, verbose_name="RFC")
    curp = models.CharField(max_length=18, verbose_name="CURP")
    nss = models.CharField(max_length=11, verbose_name="NSS")
    nombre = models.CharField(max_length=255, verbose_name="Nombre")
    rfc_contratista = models.CharField(max_length=13, blank=True, null=True, verbose_name="RFC (Contratista)")
    sdi = models.DecimalField(max_digits=12, decimal_places=2, default=0, verbose_name="SDI")
    sbc = models.DecimalField(max_digits=12, decimal_places=2, default=0, verbose_name="SBC")

    # 3. Percepciones
    # Exento
    vacaciones_exento = models.DecimalField(max_digits=12, decimal_places=2, default=0, verbose_name="Vacaciones (Exento)")
    vacaciones_dignas_exento = models.DecimalField(max_digits=12, decimal_places=2, default=0, verbose_name="Vacaciones Dignas (Exento)")
    aguinaldo_exento = models.DecimalField(max_digits=12, decimal_places=2, default=0, verbose_name="Aguinaldo (Exento)")
    
    # Gravado
    sueldo_gravado = models.DecimalField(max_digits=12, decimal_places=2, default=0, verbose_name="Sueldo (Gravado)")
    vacaciones_gravado = models.DecimalField(max_digits=12, decimal_places=2, default=0, verbose_name="Vacaciones (Gravado)")
    vacaciones_dignas_gravado = models.DecimalField(max_digits=12, decimal_places=2, default=0, verbose_name="Vacaciones Dignas (Gravado)")
    aguinaldo_gravado = models.DecimalField(max_digits=12, decimal_places=2, default=0, verbose_name="Aguinaldo (Gravado)")
    percepciones_detalladas = models.JSONField(default=dict, blank=True, verbose_name="Detalle de Percepciones SAT")
    deducciones_detalladas = models.JSONField(default=dict, blank=True, verbose_name="Detalle de Deducciones SAT")
    retiros_ahorro_excedido = models.BooleanField(default=False, verbose_name="Más de 2 retiros de Fondo de Ahorro")

    @property
    def total_percepciones(self):
        from decimal import Decimal
        total = Decimal('0.00')
        if self.percepciones_detalladas:
            for code, values in self.percepciones_detalladas.items():
                try:
                    total += Decimal(str(values.get('gravado', 0) or 0))
                except:
                    pass
                try:
                    total += Decimal(str(values.get('exento', 0) or 0))
                except:
                    pass
        else:
            # Fallback to legacy fields
            total += (self.vacaciones_exento or 0) + (self.vacaciones_dignas_exento or 0) + (self.aguinaldo_exento or 0) + \
                     (self.sueldo_gravado or 0) + (self.vacaciones_gravado or 0) + (self.vacaciones_dignas_gravado or 0) + \
                     (self.aguinaldo_gravado or 0)
        return total

    def __str__(self):
        return f"Nómina {self.folio or self.id} - {self.nombre} ({self.periodo})"

    class Meta:
        verbose_name = "Nómina"
        verbose_name_plural = "Nóminas"
        ordering = ['-fecha_pago', 'nombre']


class FielContratista(models.Model):
    """Almacena los archivos de la FIEL de un contratista de forma cifrada."""
    contratista = models.OneToOneField(Contratista, on_delete=models.CASCADE, related_name="fiel")
    
    # Contenido cifrado (Base64)
    certificado_cifrado = models.TextField(verbose_name="Certificado (.cer) Cifrado")
    llave_privada_cifrada = models.TextField(verbose_name="Llave Privada (.key) Cifrada")
    
    # RFC que ampara esta FIEL (para validación)
    rfc_fiel = models.CharField(max_length=13, verbose_name="RFC de la FIEL")
    
    # Llave de datos cifrada con Master Key (Envelope Encryption)
    data_key_cifrada = models.TextField(verbose_name="Data Key Cifrada")
    
    fecha_alta = models.DateTimeField(auto_now_add=True)
    ultima_actualizacion = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"FIEL - {self.rfc_fiel} ({self.contratista.nombre_razon_social})"

    class Meta:
        verbose_name = "FIEL Contratista"
        verbose_name_plural = "FIELs de Contratistas"


class SolicitudDescargaSAT(models.Model):
    """Rastreo de solicitudes de descarga masiva ante el SAT."""
    ESTADO_CHOICES = [
        ('solicitada', 'Solicitada'),
        ('en_proceso', 'En Proceso'),
        ('terminada', 'Terminada'),
        ('error', 'Error'),
        ('procesada', 'Procesada / Integrada'),
    ]
    ESTATUS_CFDI_CHOICES = [
        ('vigente', 'Vigentes'),
        ('cancelado', 'Cancelados'),
    ]

    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE)
    contratista = models.ForeignKey(Contratista, on_delete=models.CASCADE, null=True, blank=True)
    usuario = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)
    id_solicitud = models.CharField(max_length=100, verbose_name="ID de Solicitud SAT")
    fecha_inicio = models.DateField()
    fecha_fin = models.DateField()
    tipo_comprobante = models.CharField(max_length=20, default="Nomina")
    estado = models.CharField(max_length=20, choices=ESTADO_CHOICES, default='solicitada')
    estatus_cfdi = models.CharField(max_length=20, choices=ESTATUS_CFDI_CHOICES, default='vigente', verbose_name="Estatus CFDI Solicitado")
    mensaje_error = models.TextField(blank=True, null=True)
    
    fecha_creacion = models.DateTimeField(auto_now_add=True)
    fecha_actualizacion = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Solicitud {self.id_solicitud} - {self.estado}"

    class Meta:
        verbose_name = "Solicitud SAT"
        verbose_name_plural = "Solicitudes"
        ordering = ['-fecha_creacion']


class ProveedorRH(models.Model):
    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, verbose_name="Empresa")
    creado_por = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='proveedores_rh_creados', verbose_name="Creado por")
    usuario = models.OneToOneField(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='proveedor_rh', verbose_name="Usuario de Acceso")
    contratista = models.ForeignKey('Contratista', on_delete=models.CASCADE, null=True, blank=True, related_name='proveedores_rh', verbose_name="Contratista")
    
    # 1. Identificación y Contacto
    clave = models.CharField(max_length=50, blank=True, null=True, verbose_name="Clave")
    rfc = models.CharField(max_length=13, verbose_name="RFC")
    nombre_razon_social = models.CharField(max_length=200, verbose_name="Nombre / Razón Social")
    correo = models.EmailField(blank=True, null=True, verbose_name="Correo Electrónico")
    telefono = models.CharField(max_length=20, blank=True, null=True, verbose_name="Teléfono")
    
    # 2. Domicilio Fiscal
    calle = models.CharField(max_length=200, blank=True, null=True, verbose_name="Calle")
    num_ext = models.CharField(max_length=50, blank=True, null=True, verbose_name="Número Exterior")
    num_int = models.CharField(max_length=50, blank=True, null=True, verbose_name="Número Interior")
    colonia = models.CharField(max_length=150, blank=True, null=True, verbose_name="Colonia")
    cp = models.CharField(max_length=50, blank=True, null=True, verbose_name="Código Postal")
    municipio_alcaldia = models.CharField(max_length=150, blank=True, null=True, verbose_name="Municipio/Alcaldía")
    domicilio = models.TextField(blank=True, null=True, verbose_name="Domicilio Fiscal")
    
    # Nuevos campos de REPSE, Registro Patronal, Entidad Federativa y Vigencia
    numero_stps = models.CharField(max_length=100, blank=True, null=True, verbose_name="Número STPS (REPSE)")
    registro_patronal = models.CharField(max_length=100, blank=True, null=True, verbose_name="Registro Patronal")
    entidad_federativa = models.CharField(max_length=100, blank=True, null=True, verbose_name="Entidad Federativa")
    fecha_vigencia = models.DateField(null=True, blank=True, verbose_name="Fecha de Vigencia")
    estado_vigencia = models.CharField(max_length=20, choices=[('vigente', 'Vigente'), ('vencido', 'Vencido')], default='vigente', verbose_name="Estado de Vigencia")
    estatus = models.CharField(max_length=20, choices=[('activo', 'Activo'), ('suspendido', 'Suspendido')], default='activo', verbose_name="Estatus")

    creado_en = models.DateTimeField(auto_now_add=True, verbose_name="Creado en")
    actualizado_en = models.DateTimeField(auto_now=True, verbose_name="Actualizado en")

    def save(self, *args, **kwargs):
        import datetime
        
        def parse_date_safely(val):
            if not val:
                return None
            if isinstance(val, str):
                val_clean = val.strip()
                if not val_clean:
                    return None
                for fmt in ('%Y-%m-%d', '%d/%m/%Y', '%Y-%m-%d %H:%M:%S'):
                    try:
                        return datetime.datetime.strptime(val_clean, fmt).date()
                    except ValueError:
                        continue
            return val

        self.fecha_vigencia = parse_date_safely(self.fecha_vigencia)

        today = datetime.date.today()
        if self.fecha_vigencia and self.fecha_vigencia < today:
            self.estado_vigencia = 'vencido'
        else:
            self.estado_vigencia = 'vigente'

        # Auto-construir domicilio
        partes = []
        if self.calle:
            partes.append(self.calle)
        if self.num_ext:
            partes.append(f"No. {self.num_ext}")
        if self.num_int:
            partes.append(f"Int. {self.num_int}")
        if self.colonia:
            partes.append(f"Col. {self.colonia}")
        if self.municipio_alcaldia:
            partes.append(self.municipio_alcaldia)
        if self.cp:
            partes.append(f"C.P. {self.cp}")
        if partes:
            self.domicilio = ", ".join(partes)

        super().save(*args, **kwargs)

    class Meta:
        verbose_name = "Proveedor (RH)"
        verbose_name_plural = "Proveedores (RH)"
        ordering = ['-creado_en']

    def __str__(self):
        return f"{self.nombre_razon_social} ({self.rfc})"

    @property
    def estado_vigencia_real(self):
        import datetime
        if self.fecha_vigencia and self.fecha_vigencia < datetime.date.today():
            return 'vencido'
        return 'vigente'


def upload_to_proveedor_doc(instance, filename):
    subdominio = instance.empresa.subdominio
    return f'tenants/{subdominio}/proveedores/documentos/{filename}'


class DocumentacionProveedor(models.Model):
    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, verbose_name="Empresa")
    proveedor = models.ForeignKey(ProveedorRH, on_delete=models.CASCADE, related_name='documentos', verbose_name="Proveedor")
    
    CATALOGO_DOCUMENTOS = CATALOGO_DOCUMENTOS_EXPEDIENTE
    
    NOMBRE_DOC_CHOICES = [(d['codigo'], d['nombre']) for d in CATALOGO_DOCUMENTOS]
    
    STATUS_DOC_CHOICES = [
        ('revision', 'En Revisión'),
        ('aprobado', 'Aprobado'),
        ('rechazado', 'Rechazado'),
    ]
    
    nombre_documento = models.CharField(max_length=60, choices=NOMBRE_DOC_CHOICES, verbose_name="Nombre del Documento")
    archivo = models.FileField(storage=protected_storage, upload_to=upload_to_proveedor_doc, verbose_name="Archivo")
    mes = models.PositiveIntegerField(verbose_name="Mes (1-12)")
    anio = models.PositiveIntegerField(verbose_name="Año")
    status = models.CharField(max_length=20, choices=STATUS_DOC_CHOICES, default='revision', verbose_name="Estatus")
    comentario_rechazo = models.TextField(blank=True, null=True, verbose_name="Comentario de Rechazo")
    
    fecha_subida = models.DateTimeField(auto_now_add=True)
    fecha_actualizacion = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.proveedor.nombre_razon_social} - {self.nombre_documento} - {self.mes}/{self.anio}"

    class Meta:
        verbose_name = "Documentación de Proveedor"
        verbose_name_plural = "Documentación de Proveedores"
        ordering = ['-fecha_subida']


class ContratistaCorreoSMTP(models.Model):
    contratista = models.OneToOneField('Contratista', on_delete=models.CASCADE, related_name='config_smtp', verbose_name="Contratista")
    smtp_host = models.CharField(max_length=255, blank=True, null=True, verbose_name="Servidor SMTP (Host)")
    smtp_port = models.IntegerField(default=587, verbose_name="Puerto SMTP")
    smtp_user = models.CharField(max_length=255, blank=True, null=True, verbose_name="Usuario SMTP (Correo)")
    smtp_password = models.CharField(max_length=255, blank=True, null=True, verbose_name="Contraseña SMTP")
    use_tls = models.BooleanField(default=True, verbose_name="Usar TLS")
    use_ssl = models.BooleanField(default=False, verbose_name="Usar SSL")
    email_remitente = models.EmailField(blank=True, null=True, verbose_name="Correo Remitente")
    nombre_remitente = models.CharField(max_length=255, blank=True, null=True, verbose_name="Nombre Remitente")

    # Correos de entrada / Notificaciones al contratista (1 Principal + 2 CC)
    email_notificacion_1 = models.EmailField(blank=True, null=True, verbose_name="Destinatario Principal")
    email_notificacion_2 = models.EmailField(blank=True, null=True, verbose_name="CC 1")
    email_notificacion_3 = models.EmailField(blank=True, null=True, verbose_name="CC 2")

    creado_en = models.DateTimeField(auto_now_add=True)
    actualizado_en = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Configuración SMTP de Contratista"
        verbose_name_plural = "Configuraciones SMTP de Contratistas"

    def __str__(self):
        return f"SMTP Contratista: {self.contratista.nombre_razon_social} ({self.smtp_user})"


class ContratistaRegistroPatronal(models.Model):
    contratista = models.ForeignKey(Contratista, on_delete=models.CASCADE, related_name='registros_patronales_adicionales', verbose_name="Contratista")
    registro_patronal = models.CharField(max_length=50, verbose_name="Registro Patronal Adicional")
    creado_en = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Registro Patronal Adicional de Contratista"
        verbose_name_plural = "Registros Patronales Adicionales de Contratistas"
        unique_together = ('contratista', 'registro_patronal')

    def __str__(self):
        return f"{self.contratista.nombre_razon_social} - {self.registro_patronal}"


def upload_to_asistencia_foto(instance, filename):
    subdominio = instance.empresa.subdominio if instance.empresa else 'default'
    fecha_str = timezone.localdate().strftime('%Y/%m')
    return f'tenants/{subdominio}/asistencias/{fecha_str}/{filename}'


class AsistenciaEmpleado(models.Model):
    TIPO_REGISTRO_CHOICES = [
        ('entrada_laboral', 'Entrada Laboral'),
        ('salida_comer', 'Salida a Comer'),
        ('regreso_comer', 'Regreso de Comer'),
        ('salida_laboral', 'Salida Laboral'),
    ]

    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, verbose_name="Empresa")
    empleado = models.ForeignKey(Empleado, on_delete=models.CASCADE, related_name='asistencias', verbose_name="Empleado")
    sucursal = models.ForeignKey('preferencias.Sucursal', on_delete=models.SET_NULL, null=True, blank=True, verbose_name="Sucursal")

    tipo = models.CharField(max_length=25, choices=TIPO_REGISTRO_CHOICES, verbose_name="Tipo de Registro")
    fecha = models.DateField(default=timezone.localdate, db_index=True, verbose_name="Fecha")
    fecha_hora = models.DateTimeField(default=timezone.now, verbose_name="Fecha y Hora")

    latitud = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True, verbose_name="Latitud")
    longitud = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True, verbose_name="Longitud")
    precision_gps = models.FloatField(null=True, blank=True, verbose_name="Precisión GPS (m)")

    foto = models.ImageField(upload_to=upload_to_asistencia_foto, null=True, blank=True, verbose_name="Fotografía")
    verificacion_facial = models.BooleanField(default=False, verbose_name="Verificación Facial Exitosa")
    similitud_facial = models.FloatField(null=True, blank=True, verbose_name="Similitud Facial (%)")
    prueba_vida_superada = models.BooleanField(default=False, verbose_name="Prueba de Vida Superada")
    ip_address = models.GenericIPAddressField(null=True, blank=True, verbose_name="Dirección IP")
    user_agent = models.CharField(max_length=255, blank=True, null=True, verbose_name="Dispositivo / Navegador")
    dispositivo_token = models.CharField(max_length=64, blank=True, null=True, verbose_name="Token de Dispositivo")
    dispositivo_nombre = models.CharField(max_length=150, blank=True, null=True, verbose_name="Dispositivo")
    notas = models.TextField(blank=True, null=True, verbose_name="Notas")
    offline_uuid = models.CharField(max_length=64, blank=True, null=True, unique=True, db_index=True, verbose_name="UUID Offline")
    sincronizado_offline = models.BooleanField(default=False, verbose_name="Sincronizado Offline")
    fecha_sincronizacion = models.DateTimeField(null=True, blank=True, verbose_name="Fecha de Sincronización")

    class Meta:
        verbose_name = "Asistencia de Empleado"
        verbose_name_plural = "Asistencias de Empleados"
        ordering = ['-fecha_hora']
        indexes = [
            models.Index(fields=['empresa', 'empleado', 'fecha']),
        ]

    def __str__(self):
        return f"{self.empleado} - {self.get_tipo_display()} ({self.fecha_hora:%d/%m/%Y %H:%M})"


def upload_to_firma_cambio_asistencia(instance, filename):
    subdominio = instance.empresa.subdominio if instance.empresa else 'default'
    return f'tenants/{subdominio}/empleados/{instance.empleado_id}/firmas_asistencia/{filename}'


class SolicitudCambioAsistencia(models.Model):
    """
    Flujo de aprobación bilateral para modificaciones de asistencias.
    Cada edición realizada por el administrador genera una solicitud pendiente que el
    colaborador aprueba desde Comunicados con verificación facial, firma autógrafa
    y desde su mismo dispositivo vinculado. Al aprobarse se aplica el cambio y se
    conserva el historial inmutable (datos_originales vs datos_actuales).
    """
    ESTADO_CHOICES = [
        ('pendiente', 'Pendiente de Aprobación'),
        ('aprobada', 'Aprobada por Colaborador'),
        ('rechazada', 'Rechazada por Colaborador'),
    ]

    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, verbose_name="Empresa")
    empleado = models.ForeignKey(
        Empleado,
        on_delete=models.CASCADE,
        related_name='solicitudes_cambio_asistencia',
        verbose_name="Empleado"
    )

    fecha_original = models.DateField(db_index=True, verbose_name="Fecha Original de Jornada")
    fecha_destino = models.DateField(verbose_name="Fecha Propuesta de Jornada")

    estado = models.CharField(
        max_length=20,
        choices=ESTADO_CHOICES,
        default='pendiente',
        db_index=True,
        verbose_name="Estado"
    )

    # Solicitante (Administrador / RH)
    solicitado_por = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='solicitudes_cambio_asistencia_creadas',
        verbose_name="Solicitado por"
    )
    solicitante_nombre = models.CharField(max_length=180, blank=True, default='', verbose_name="Nombre del Solicitante")
    fecha_solicitud = models.DateTimeField(auto_now_add=True, verbose_name="Fecha de Solicitud")
    notas_observaciones = models.TextField(blank=True, default='', verbose_name="Notas / Observaciones")

    # Snapshots estructurados (Original vs Propuesto/Actual)
    datos_originales = models.JSONField(default=dict, verbose_name="Datos Originales de la Asistencia")
    datos_propuestos = models.JSONField(default=dict, verbose_name="Datos Propuestos")
    datos_actuales = models.JSONField(null=True, blank=True, verbose_name="Datos Actuales Aplicados")
    resumen_cambios = models.JSONField(default=list, verbose_name="Resumen de Cambios")

    # Datos de aceptación / firma del colaborador
    respondido_en = models.DateTimeField(null=True, blank=True, verbose_name="Fecha y Hora de Respuesta")
    nombre_colaborador_snapshot = models.CharField(max_length=255, blank=True, default='', verbose_name="Nombre Completo del Colaborador al Aceptar")
    num_empleado_snapshot = models.CharField(max_length=40, blank=True, default='', verbose_name="No. Empleado al Aceptar")
    firma_colaborador = models.ImageField(
        upload_to=upload_to_firma_cambio_asistencia,
        null=True,
        blank=True,
        verbose_name="Firma Autógrafa del Colaborador"
    )
    verificacion_facial_aprobada = models.BooleanField(default=False, verbose_name="Verificación Facial Aprobada")
    similitud_facial = models.FloatField(null=True, blank=True, verbose_name="Similitud Facial (%)")
    prueba_vida_superada = models.BooleanField(default=False, verbose_name="Prueba de Vida Superada")
    dispositivo_token = models.CharField(max_length=64, blank=True, default='', verbose_name="Token de Dispositivo")
    dispositivo_nombre = models.CharField(max_length=150, blank=True, default='', verbose_name="Dispositivo")
    ip_address = models.GenericIPAddressField(null=True, blank=True, verbose_name="Dirección IP")
    user_agent = models.CharField(max_length=255, blank=True, default='', verbose_name="Navegador / User Agent")
    texto_consentimiento = models.TextField(blank=True, default='', verbose_name="Leyenda de Aceptación")
    motivo_rechazo = models.TextField(blank=True, default='', verbose_name="Motivo de Rechazo")

    class Meta:
        verbose_name = "Solicitud de Cambio de Asistencia"
        verbose_name_plural = "Solicitudes de Cambio de Asistencia"
        ordering = ['-fecha_solicitud', '-id']
        indexes = [
            models.Index(fields=['empresa', 'empleado', 'estado']),
            models.Index(fields=['empresa', 'empleado', 'fecha_original']),
        ]

    def __str__(self):
        return f"Cambio Asistencia {self.empleado} ({self.fecha_original:%d/%m/%Y}) - {self.get_estado_display()}"


def upload_to_empleado_expediente(instance, filename):
    subdominio = instance.empresa.subdominio if instance.empresa else 'default'
    return f'tenants/{subdominio}/empleados/{instance.empleado_id}/expediente/{filename}'


class DocumentoRequeridoEmpleado(models.Model):
    """Catálogo configurable por empresa de documentos requeridos para el expediente digital del empleado."""
    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, related_name='documentos_requeridos_empleado', verbose_name="Empresa")
    nombre = models.CharField(max_length=120, verbose_name="Nombre del Documento")
    obligatorio = models.BooleanField(default=True, verbose_name="Obligatorio")
    orden = models.PositiveIntegerField(default=1, verbose_name="Orden")
    activo = models.BooleanField(default=True, verbose_name="Activo")
    fecha_creacion = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Documento Requerido de Empleado"
        verbose_name_plural = "Documentos Requeridos de Empleados"
        ordering = ['orden', 'id']
        unique_together = ('empresa', 'nombre')

    def __str__(self):
        return f"{self.nombre} ({self.empresa})"


class ExpedienteDigitalEmpleado(models.Model):
    """Documentos digitales subidos por el empleado o RH para integrar su expediente."""
    STATUS_CHOICES = [
        ('revision', 'En Revisión'),
        ('aprobado', 'Aprobado'),
        ('rechazado', 'Rechazado'),
    ]

    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, verbose_name="Empresa")
    empleado = models.ForeignKey(Empleado, on_delete=models.CASCADE, related_name='expediente_documentos', verbose_name="Empleado")
    documento_requerido = models.ForeignKey(DocumentoRequeridoEmpleado, on_delete=models.CASCADE, related_name='archivos_empleados', verbose_name="Documento Requerido")
    archivo = models.FileField(storage=protected_storage, upload_to=upload_to_empleado_expediente, verbose_name="Archivo")
    nombre_archivo = models.CharField(max_length=255, blank=True, verbose_name="Nombre del Archivo")
    estatus = models.CharField(max_length=20, choices=STATUS_CHOICES, default='revision', verbose_name="Estatus")
    comentario_rechazo = models.TextField(blank=True, null=True, verbose_name="Motivo de Rechazo")
    subido_por = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, verbose_name="Subido por")
    fecha_subida = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Documento de Expediente de Empleado"
        verbose_name_plural = "Documentos de Expedientes de Empleados"
        unique_together = ('empleado', 'documento_requerido')
        ordering = ['documento_requerido__orden', 'id']

    def __str__(self):
        return f"{self.empleado} - {self.documento_requerido.nombre} ({self.get_estatus_display()})"


@receiver(post_delete, sender=ExpedienteDigitalEmpleado)
def eliminar_archivo_fisico_expediente_empleado(sender, instance, **kwargs):
    """Elimina el archivo físico del servidor al borrar el registro del expediente."""
    if instance.archivo:
        try:
            if os.path.isfile(instance.archivo.path):
                os.remove(instance.archivo.path)
        except Exception:
            pass


def _default_dias_laborales():
    return [0, 1, 2, 3, 4, 5]


class ConfiguracionJornadaLaboral(models.Model):
    """Parámetros por empresa para cálculo de horas ordinarias y extras en reportes de asistencia."""
    PERIODO_ACUMULACION_CHOICES = [
        ('semanal', 'Semanal'),
        ('quincenal', 'Quincenal'),
        ('mensual', 'Mensual'),
        ('diario', 'Diario'),
    ]
    DIA_INICIO_SEMANA_CHOICES = [
        (0, 'Lunes'),
        (1, 'Martes'),
        (2, 'Miércoles'),
        (3, 'Jueves'),
        (4, 'Viernes'),
        (5, 'Sábado'),
        (6, 'Domingo'),
    ]

    empresa = models.OneToOneField(
        Empresa,
        on_delete=models.CASCADE,
        related_name='configuracion_jornada_laboral',
        verbose_name="Empresa",
    )
    horas_ordinarias_semanales = models.DecimalField(
        max_digits=5, decimal_places=2, default=Decimal('48.00'),
        verbose_name="Horas ordinarias semanales",
    )
    jornada_total_diaria = models.DecimalField(
        max_digits=5, decimal_places=2, default=Decimal('8.00'),
        verbose_name="Horas ordinarias diarias",
    )
    limite_horas_extras_dobles = models.DecimalField(
        max_digits=5, decimal_places=2, default=Decimal('9.00'),
        verbose_name="Límite semanal de horas dobles",
    )
    limite_horas_extras_triples = models.DecimalField(
        max_digits=5, decimal_places=2, default=Decimal('4.00'),
        verbose_name="Límite semanal de horas triples",
    )
    multiplicador_horas_dobles = models.DecimalField(
        max_digits=4, decimal_places=2, default=Decimal('2.00'),
        verbose_name="Multiplicador de horas dobles",
    )
    multiplicador_horas_triples = models.DecimalField(
        max_digits=4, decimal_places=2, default=Decimal('3.00'),
        verbose_name="Multiplicador de horas triples",
    )
    maximo_horas_extras_dia = models.DecimalField(
        max_digits=5, decimal_places=2, default=Decimal('5.00'),
        verbose_name="Máximo diario de horas extras",
    )
    maximo_dias_horas_extras = models.PositiveIntegerField(
        default=5,
        verbose_name="Máximo de días con horas extras",
    )
    periodo_acumulacion = models.CharField(
        max_length=20,
        choices=PERIODO_ACUMULACION_CHOICES,
        default='semanal',
        verbose_name="Periodo de acumulación",
    )
    dia_inicio_semana = models.PositiveSmallIntegerField(
        choices=DIA_INICIO_SEMANA_CHOICES,
        default=0,
        verbose_name="Día de inicio de semana",
    )
    minutos_tolerancia = models.PositiveIntegerField(
        default=10,
        verbose_name="Minutos de tolerancia",
    )
    dias_laborales = models.JSONField(
        default=_default_dias_laborales,
        verbose_name="Días laborales",
    )
    fecha_actualizacion = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Configuración de Jornada Laboral"
        verbose_name_plural = "Configuraciones de Jornadas Laborales"

    @property
    def dias_laborales_set(self):
        vals = self.dias_laborales if isinstance(self.dias_laborales, list) else [0, 1, 2, 3, 4, 5]
        parsed = {int(d) for d in vals if str(d).isdigit() and 0 <= int(d) <= 6}
        return parsed or {0, 1, 2, 3, 4, 5}

    def save(self, *args, **kwargs):
        if self.horas_ordinarias_semanales is None and self.jornada_total_diaria is not None:
            dias_cnt = max(1, len(self.dias_laborales_set))
            self.horas_ordinarias_semanales = (self.jornada_total_diaria * Decimal(str(dias_cnt))).quantize(Decimal('0.01'))
        self.periodo_acumulacion = 'semanal'
        super().save(*args, **kwargs)

    def __str__(self):
        return f"Jornada Laboral ({self.empresa})"

    @classmethod
    def para_empresa(cls, empresa):
        """Retorna la configuración guardada o una instancia con valores predeterminados."""
        if not empresa:
            return cls()
        obj = cls.objects.filter(empresa=empresa).first()
        return obj if obj else cls(empresa=empresa)


class TipoTurno(models.Model):
    """Configuración de turnos específicos por empresa para empleados."""
    empresa = models.ForeignKey(
        Empresa,
        on_delete=models.CASCADE,
        related_name='tipos_turno',
        verbose_name="Empresa"
    )
    nombre = models.CharField(max_length=100, verbose_name="Nombre del Turno")
    descripcion = models.CharField(max_length=255, blank=True, null=True, verbose_name="Descripción")
    activo = models.BooleanField(default=True, verbose_name="Activo")

    # 1. Horario
    hora_entrada = models.TimeField(default='08:00', verbose_name="Entrada")
    hora_salida_comida = models.TimeField(null=True, blank=True, default='14:00', verbose_name="Salida a comida")
    hora_regreso_comida = models.TimeField(null=True, blank=True, default='15:00', verbose_name="Regreso de comida")
    hora_salida = models.TimeField(default='17:00', verbose_name="Salida")

    # 2. Configuración de jornada
    jornada_diaria_horas = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal('8.00'), verbose_name="Jornada diaria (Horas)")
    jornada_semanal_horas = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal('48.00'), verbose_name="Jornada semanal (Horas)")
    inicio_semana = models.PositiveSmallIntegerField(
        choices=ConfiguracionJornadaLaboral.DIA_INICIO_SEMANA_CHOICES,
        default=0,
        verbose_name="Inicio de semana"
    )
    tiempo_comida_minutos = models.PositiveIntegerField(default=60, verbose_name="Tiempo de comida (Minutos)")
    comida_computable = models.BooleanField(default=False, verbose_name="Comida computable")

    # 3. Horas extraordinarias
    horas_dobles = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal('9.00'), verbose_name="Horas dobles")
    horas_triples_adicionales = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal('4.00'), verbose_name="Horas triples")
    maximo_horas_extras_diario = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal('1.00'), verbose_name="Máximo diario de horas extras")
    maximo_dias_horas_extras = models.PositiveIntegerField(default=1, verbose_name="Máximo de días con horas extras")

    # 4. Control de asistencia
    tolerancia_entrada_minutos = models.PositiveIntegerField(default=10, verbose_name="Tolerancia entrada (Minutos)")
    tolerancia_salida_minutos = models.PositiveIntegerField(default=0, verbose_name="Tolerancia salida (Minutos)")
    dias_laborales = models.JSONField(default=_default_dias_laborales, verbose_name="Días laborales")

    fecha_creacion = models.DateTimeField(auto_now_add=True)
    fecha_actualizacion = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Tipo de Turno"
        verbose_name_plural = "Tipos de Turno"
        ordering = ['nombre']

    @property
    def dias_laborales_set(self):
        vals = self.dias_laborales if isinstance(self.dias_laborales, list) else [0, 1, 2, 3, 4, 5]
        parsed = {int(d) for d in vals if str(d).isdigit() and 0 <= int(d) <= 6}
        return parsed or {0, 1, 2, 3, 4, 5}

    def save(self, *args, **kwargs):
        if self.jornada_semanal_horas is None and self.jornada_diaria_horas is not None:
            dias_cnt = max(1, len(self.dias_laborales_set))
            self.jornada_semanal_horas = (self.jornada_diaria_horas * Decimal(str(dias_cnt))).quantize(Decimal('0.01'))
        super().save(*args, **kwargs)

    def __str__(self):
        ent = self.hora_entrada.strftime('%H:%M') if hasattr(self.hora_entrada, 'strftime') else str(self.hora_entrada)
        sal = self.hora_salida.strftime('%H:%M') if hasattr(self.hora_salida, 'strftime') else str(self.hora_salida)
        return f"{self.nombre} ({ent} - {sal})"


class VigenciaJornadaLaboral(models.Model):
    """Historial con fecha de vigencia para la transición gradual de jornada semanal (48h -> 40h)."""
    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, related_name='vigencias_jornada', verbose_name="Empresa")
    tipo_turno = models.ForeignKey(
        TipoTurno,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='vigencias',
        verbose_name="Tipo de Turno",
    )
    fecha_inicio_vigencia = models.DateField(db_index=True, verbose_name="Vigente desde")
    jornada_diaria_horas = models.DecimalField(max_digits=5, decimal_places=2, verbose_name="Jornada diaria (Horas)")
    jornada_semanal_horas = models.DecimalField(max_digits=5, decimal_places=2, verbose_name="Jornada semanal (Horas)")
    dias_laborales = models.JSONField(default=_default_dias_laborales, verbose_name="Días laborales")
    registrado_por = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='vigencias_jornada_registradas',
        verbose_name="Registrado por",
    )
    fecha_creacion = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Vigencia de Jornada Laboral"
        verbose_name_plural = "Vigencias de Jornada Laboral"
        ordering = ['-fecha_inicio_vigencia', '-id']
        indexes = [
            models.Index(fields=['empresa', 'tipo_turno', 'fecha_inicio_vigencia']),
        ]

    @property
    def dias_laborales_set(self):
        vals = self.dias_laborales if isinstance(self.dias_laborales, list) else [0, 1, 2, 3, 4, 5]
        parsed = {int(d) for d in vals if str(d).isdigit() and 0 <= int(d) <= 6}
        return parsed or {0, 1, 2, 3, 4, 5}

    def __str__(self):
        target = self.tipo_turno.nombre if self.tipo_turno else "General"
        return f"{target} ({self.jornada_semanal_horas}h desde {self.fecha_inicio_vigencia:%d/%m/%Y})"


class AusenciaEmpleado(models.Model):
    """Registro de ausencias por periodo (Vacaciones, Incapacidades, Permiso) que impactan reportes y dashboard."""
    TIPO_CHOICES = [
        ('vacaciones', 'Vacaciones'),
        ('incapacidades', 'Incapacidades'),
        ('permiso', 'Permiso'),
    ]
    ESTADO_CHOICES = [
        ('pendiente_jefe', 'Pendiente Jefe'),
        ('pendiente_admin', 'Pendiente Administrativo'),
        ('aprobada', 'Aprobada'),
        ('rechazada', 'Rechazada'),
    ]

    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, verbose_name="Empresa")
    empleado = models.ForeignKey(
        Empleado,
        on_delete=models.CASCADE,
        related_name='ausencias',
        verbose_name="Empleado"
    )
    tipo = models.CharField(max_length=20, choices=TIPO_CHOICES, db_index=True, verbose_name="Tipo de Ausencia")
    estado = models.CharField(
        max_length=20,
        choices=ESTADO_CHOICES,
        default='aprobada',
        db_index=True,
        verbose_name="Estado"
    )
    fecha_inicio = models.DateField(db_index=True, verbose_name="Fecha de Inicio")
    fecha_fin = models.DateField(db_index=True, verbose_name="Fecha de Fin")
    descripcion = models.TextField(blank=True, default='', verbose_name="Descripción / Nota")
    serie_folio_incapacidad = models.CharField(
        max_length=8, blank=True, default='', verbose_name="Serie y Folio de Incapacidad"
    )
    certificado_incapacidad = models.FileField(
        upload_to='ausencias/incapacidades/', null=True, blank=True, verbose_name="Certificado de Incapacidad"
    )
    solicitado_por_empleado = models.BooleanField(default=False, verbose_name="Solicitado desde Portal")
    registrado_por = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='ausencias_registradas',
        verbose_name="Registrado por"
    )
    aprobado_jefe_por = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='ausencias_aprobadas_jefe',
        verbose_name="1ª Aprobación (Jefe)"
    )
    fecha_aprobacion_jefe = models.DateTimeField(null=True, blank=True)
    aprobado_admin_por = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='ausencias_aprobadas_admin',
        verbose_name="2ª Aprobación (Admin)"
    )
    fecha_aprobacion_admin = models.DateTimeField(null=True, blank=True)
    rechazado_por = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='ausencias_rechazadas',
        verbose_name="Rechazado por"
    )
    fecha_rechazo = models.DateTimeField(null=True, blank=True)
    motivo_rechazo = models.TextField(blank=True, default='', verbose_name="Motivo de Rechazo")
    notificacion_empleado_vista = models.BooleanField(default=False, verbose_name="Notificación de estado vista")
    fecha_creacion = models.DateTimeField(auto_now_add=True)
    fecha_actualizacion = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Ausencia de Empleado"
        verbose_name_plural = "Ausencias de Empleados"
        ordering = ['-fecha_inicio', '-id']
        indexes = [
            models.Index(fields=['empresa', 'fecha_inicio', 'fecha_fin']),
            models.Index(fields=['empleado', 'fecha_inicio', 'fecha_fin']),
        ]

    @property
    def total_dias(self):
        if self.fecha_inicio and self.fecha_fin and self.fecha_fin >= self.fecha_inicio:
            return (self.fecha_fin - self.fecha_inicio).days + 1
        return 1

    def __str__(self):
        return f"{self.empleado} - {self.get_tipo_display()} ({self.fecha_inicio:%d/%m/%Y} - {self.fecha_fin:%d/%m/%Y})"




