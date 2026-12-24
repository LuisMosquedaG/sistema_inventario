import base64
import json
import math
import os
import re
import uuid
from collections import defaultdict
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from io import BytesIO

from PIL import Image, ImageOps

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.core.files.base import ContentFile
from django.db import transaction
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from preferencias.permissions import require_hr_permission, user_has_hr_permission
from functools import wraps


def _require_any_hr_permission(perm_pairs, json_response=False):
    """Permite el acceso si el usuario cumple al menos uno de los pares (submodulo, accion)."""
    def decorator(view_func):
        @wraps(view_func)
        def wrapped(request, *args, **kwargs):
            if any(user_has_hr_permission(request, sub, acc) for sub, acc in perm_pairs):
                return view_func(request, *args, **kwargs)
            if json_response:
                return JsonResponse({'success': False, 'error': 'No cuentas con permiso para esta acción.'}, status=403)
            messages.error(request, 'No cuentas con permiso para esta acción.')
            return redirect('dashboard_inicio')
        return wrapped
    return decorator
from ..models import (
    AsistenciaEmpleado,
    AusenciaEmpleado,
    ConfiguracionJornadaLaboral,
    Contratista,
    Empleado,
    SolicitudCambioAsistencia,
    TipoTurno,
    VigenciaJornadaLaboral,
)
from .utils import get_empresa_actual


def _formatear_duracion(td):
    """Convierte un timedelta positivo a texto legible (ej. '8h 15m')."""
    if not td or td.total_seconds() <= 0:
        return '--'
    total_mins = int(td.total_seconds() // 60)
    horas = total_mins // 60
    minutos = total_mins % 60
    return f"{horas}h {minutos:02d}m"


def _agrupar_asistencias_por_dia(registros_qs):
    """Agrupa objetos AsistenciaEmpleado por fecha local y calcula tiempos por jornada."""
    dias_map = {}
    registros = (
        registros_qs.order_by('fecha', 'fecha_hora')
        if hasattr(registros_qs, 'order_by')
        else sorted(registros_qs, key=lambda r: (r.fecha, r.fecha_hora))
    )
    for reg in registros:
        fecha_key = reg.fecha
        if fecha_key not in dias_map:
            dias_map[fecha_key] = {
                'fecha': fecha_key,
                'entrada_laboral': None,
                'salida_comer': None,
                'regreso_comer': None,
                'salida_laboral': None,
                'todos': [],
            }
        dia = dias_map[fecha_key]
        dia['todos'].append(reg)
        # Primer registro de entrada, y último de salida en caso de múltiples intentos
        if reg.tipo == 'entrada_laboral' and dia['entrada_laboral'] is None:
            dia['entrada_laboral'] = reg
        elif reg.tipo == 'salida_comer' and dia['salida_comer'] is None:
            dia['salida_comer'] = reg
        elif reg.tipo == 'regreso_comer':
            dia['regreso_comer'] = reg
        elif reg.tipo == 'salida_laboral':
            dia['salida_laboral'] = reg

    # Emparejar turnos nocturnos guardados con fechas distintas (ej. entrada noche día N y salida mañana día N+1)
    fechas_ordenadas = sorted(dias_map.keys())
    for fecha_k in fechas_ordenadas:
        dia_actual = dias_map.get(fecha_k)
        if not dia_actual:
            continue
        ent = dia_actual['entrada_laboral']
        if ent and dia_actual['salida_laboral'] is None and timezone.localtime(ent.fecha_hora).hour >= 18:
            next_day = fecha_k + timedelta(days=1)
            dia_siguiente = dias_map.get(next_day)
            if dia_siguiente and dia_siguiente['salida_laboral']:
                sal_candidata = dia_siguiente['salida_laboral']
                if ent.fecha_hora < sal_candidata.fecha_hora <= ent.fecha_hora + timedelta(hours=18):
                    dia_actual['salida_laboral'] = sal_candidata
                    dia_actual['todos'].append(sal_candidata)
                    if dia_siguiente['regreso_comer'] and not dia_actual['regreso_comer']:
                        dia_actual['regreso_comer'] = dia_siguiente['regreso_comer']
                        dia_actual['todos'].append(dia_siguiente['regreso_comer'])
                    if dia_siguiente['salida_comer'] and not dia_actual['salida_comer']:
                        dia_actual['salida_comer'] = dia_siguiente['salida_comer']
                        dia_actual['todos'].append(dia_siguiente['salida_comer'])

                    dia_siguiente['salida_laboral'] = None
                    if sal_candidata in dia_siguiente['todos']:
                        dia_siguiente['todos'].remove(sal_candidata)
                    if not dia_siguiente['entrada_laboral'] and not dia_siguiente['todos']:
                        del dias_map[next_day]

    resumen_dias = []
    total_segundos_laborados = 0
    for fecha_key in sorted(dias_map.keys(), reverse=True):
        dia = dias_map[fecha_key]
        ent = dia['entrada_laboral']
        sal_com = dia['salida_comer']
        reg_com = dia['regreso_comer']
        sal = dia['salida_laboral']

        td_comida = None
        if sal_com and reg_com and reg_com.fecha_hora > sal_com.fecha_hora:
            td_comida = reg_com.fecha_hora - sal_com.fecha_hora

        td_bruto = None
        td_laborado = None
        if ent and sal and sal.fecha_hora > ent.fecha_hora:
            td_bruto = sal.fecha_hora - ent.fecha_hora
            td_laborado = td_bruto - td_comida if td_comida and td_bruto > td_comida else td_bruto
            total_segundos_laborados += int(td_laborado.total_seconds())

        ips_orden = []
        ips_detalle = []
        dispositivos_orden = []
        dispositivos_detalle = []
        tokens_orden = []
        for reg in dia['todos']:
            ip_val = (getattr(reg, 'ip_address', None) or '').strip()
            if ip_val:
                if ip_val not in ips_orden:
                    ips_orden.append(ip_val)
                tipo_lbl = reg.get_tipo_display() if hasattr(reg, 'get_tipo_display') else reg.tipo
                ips_detalle.append(f"{tipo_lbl}: {ip_val}")

            disp_val = (getattr(reg, 'dispositivo_nombre', None) or '').strip()
            tok_val = (getattr(reg, 'dispositivo_token', None) or '').strip()
            if disp_val:
                if disp_val not in dispositivos_orden:
                    dispositivos_orden.append(disp_val)
                tipo_lbl = reg.get_tipo_display() if hasattr(reg, 'get_tipo_display') else reg.tipo
                dispositivos_detalle.append(f"{tipo_lbl}: {disp_val}")
            if tok_val and tok_val not in tokens_orden:
                tokens_orden.append(tok_val)

        ip_principal = (getattr(ent, 'ip_address', None) or '').strip() if ent else ''
        if not ip_principal and ips_orden:
            ip_principal = ips_orden[0]

        dispositivo_principal = (getattr(ent, 'dispositivo_nombre', None) or '').strip() if ent else ''
        if not dispositivo_principal and dispositivos_orden:
            dispositivo_principal = dispositivos_orden[0]

        token_principal = (getattr(ent, 'dispositivo_token', None) or '').strip() if ent else ''
        if not token_principal and tokens_orden:
            token_principal = tokens_orden[0]
        token_corto = token_principal[:8].upper() if token_principal else ''

        es_turno_nocturno = False
        if ent and sal and timezone.localtime(sal.fecha_hora).date() > timezone.localtime(ent.fecha_hora).date():
            es_turno_nocturno = True
        elif ent and timezone.localtime(ent.fecha_hora).hour >= 18:
            es_turno_nocturno = True

        dia['es_turno_nocturno'] = es_turno_nocturno
        dia['tiempo_comida'] = _formatear_duracion(td_comida)
        dia['tiempo_bruto'] = _formatear_duracion(td_bruto)
        dia['tiempo_laborado'] = _formatear_duracion(td_laborado)
        dia['segundos_brutos'] = int(td_bruto.total_seconds()) if td_bruto else 0
        dia['segundos_laborados'] = int(td_laborado.total_seconds()) if td_laborado else 0
        dia['columnas_checadas'] = [ent, sal_com, reg_com, sal]
        dia['ip_principal'] = ip_principal
        dia['ips_extra_count'] = max(0, len(ips_orden) - 1)
        dia['ips_tooltip'] = ' | '.join(ips_detalle) if ips_detalle else 'Sin IP registrada'
        dia['ips_excel'] = ips_orden[0] if len(ips_orden) == 1 else (' | '.join(ips_detalle) if ips_detalle else '--')
        dia['dispositivo_principal'] = dispositivo_principal
        dia['dispositivo_token_corto'] = token_corto
        dia['dispositivos_tooltip'] = ' | '.join(dispositivos_detalle) if dispositivos_detalle else 'Sin dispositivo vinculado'
        dia['dispositivo_excel'] = dispositivos_orden[0] if len(dispositivos_orden) == 1 else (' | '.join(dispositivos_detalle) if dispositivos_detalle else '--')
        resumen_dias.append(dia)

    return resumen_dias, total_segundos_laborados


def _device_signer():
    return signing.Signer(salt='asistencia-device-v1')


def _cookie_dispositivo_name(empleado_id):
    return f"att_dev_{empleado_id}"


def _firmar_token_dispositivo(empleado_id, token_uuid):
    return _device_signer().sign(f"{empleado_id}:{token_uuid}")


def _leer_token_dispositivo_request(request, empleado):
    candidatos = [
        request.COOKIES.get(_cookie_dispositivo_name(empleado.id)),
        (request.POST.get('device_token') or '').strip(),
    ]
    signer = _device_signer()
    prefijo = f"{empleado.id}:"
    for raw in candidatos:
        if not raw:
            continue
        try:
            valor = signer.unsign(raw)
        except signing.BadSignature:
            continue
        if valor.startswith(prefijo):
            token = valor[len(prefijo):].strip()
            if token:
                return token
    return None


def _resumir_dispositivo(dispositivo_nombre_raw, user_agent):
    limpio = ' '.join((dispositivo_nombre_raw or '').split())[:150]
    if limpio:
        return limpio
    ua = (user_agent or '').lower()
    if 'iphone' in ua:
        os_name = 'iPhone'
    elif 'ipad' in ua:
        os_name = 'iPad'
    elif 'android' in ua:
        os_name = 'Android'
    elif 'windows' in ua:
        os_name = 'Windows'
    elif 'mac os' in ua or 'macintosh' in ua:
        os_name = 'Mac'
    else:
        os_name = 'Navegador'

    if 'edg' in ua:
        browser = 'Edge'
    elif 'opr/' in ua or 'opera' in ua:
        browser = 'Opera'
    elif 'crios' in ua or ('chrome' in ua and 'chromium' not in ua):
        browser = 'Chrome'
    elif 'fxios' in ua or 'firefox' in ua:
        browser = 'Firefox'
    elif 'safari' in ua:
        browser = 'Safari'
    else:
        browser = ''

    return f"{os_name} • {browser}" if browser else os_name


def _obtener_ip_cliente(request):
    x_forwarded = request.META.get('HTTP_X_FORWARDED_FOR')
    if x_forwarded:
        return x_forwarded.split(',')[0].strip()
    return request.META.get('REMOTE_ADDR')


def _optimizar_foto_asistencia(foto_file, nombre_base):
    """Redimensiona proporcionalmente (máx. 1080px) y comprime a JPEG progresivo sin perder nitidez."""
    if not foto_file:
        return foto_file
    try:
        foto_file.seek(0)
        img = Image.open(foto_file)
        img = ImageOps.exif_transpose(img)

        if img.mode in ('RGBA', 'LA') or (img.mode == 'P' and 'transparency' in img.info):
            fondo = Image.new('RGB', img.size, (255, 255, 255))
            rgba = img.convert('RGBA')
            fondo.paste(rgba, mask=rgba.split()[3])
            img = fondo
        elif img.mode != 'RGB':
            img = img.convert('RGB')

        max_dim = 1080
        if max(img.width, img.height) > max_dim:
            resample = getattr(Image, 'Resampling', Image).LANCZOS
            img.thumbnail((max_dim, max_dim), resample)

        target_max_bytes = 220 * 1024
        buffer = BytesIO()
        for calidad in (84, 78, 72, 66):
            buffer = BytesIO()
            img.save(buffer, format='JPEG', quality=calidad, optimize=True, progressive=True)
            if buffer.tell() <= target_max_bytes:
                break

        base_sin_ext = nombre_base.rsplit('.', 1)[0]
        return ContentFile(buffer.getvalue(), name=f"{base_sin_ext}.jpg")
    except Exception:
        try:
            foto_file.seek(0)
        except Exception:
            pass
        return foto_file


def _decodificar_foto_base64(data_url, filename_prefix):
    if not data_url or ';base64,' not in data_url:
        return None
    header, b64_data = data_url.split(';base64,', 1)
    ext = 'jpg'
    if 'png' in header.lower():
        ext = 'png'
    elif 'webp' in header.lower():
        ext = 'webp'
    decoded = base64.b64decode(b64_data)
    return ContentFile(decoded, name=f"{filename_prefix}_{uuid.uuid4().hex[:8]}.{ext}")


_MAX_TURNO_ABIERTO_HORAS = 24
_FACE_DESCRIPTOR_LEN = 128
_FACE_DISTANCE_THRESHOLD = 0.56


def _parsear_descriptor_facial(raw_value):
    """Valida y normaliza un vector facial de 128 floats enviado por face-api."""
    if raw_value is None:
        return None
    data = raw_value
    if isinstance(raw_value, str):
        raw_value = raw_value.strip()
        if not raw_value:
            return None
        try:
            data = json.loads(raw_value)
        except (ValueError, TypeError):
            return None
    if not isinstance(data, list) or len(data) != _FACE_DESCRIPTOR_LEN:
        return None
    vector = []
    norm_sq = 0.0
    for val in data:
        try:
            f = float(val)
        except (TypeError, ValueError):
            return None
        if not math.isfinite(f):
            return None
        vector.append(round(f, 6))
        norm_sq += f * f
    norm = math.sqrt(norm_sq)
    if norm < 0.1 or norm > 10.0:
        return None
    return vector


def _comparar_descriptores_faciales(desc_actual, desc_ref):
    """Compara dos descriptores 128-D. Retorna (coincide, distancia_euclidiana, similitud_pct)."""
    dist_sq = 0.0
    dot = 0.0
    norm_a_sq = 0.0
    norm_b_sq = 0.0
    for a, b in zip(desc_actual, desc_ref):
        diff = a - b
        dist_sq += diff * diff
        dot += a * b
        norm_a_sq += a * a
        norm_b_sq += b * b

    dist = math.sqrt(dist_sq)
    denom = math.sqrt(norm_a_sq) * math.sqrt(norm_b_sq)
    cos_sim = (dot / denom) if denom > 0 else 0.0
    similitud_pct = round(max(0.0, min(100.0, cos_sim * 100.0)), 1)
    coincide = dist <= _FACE_DISTANCE_THRESHOLD
    return coincide, round(dist, 4), similitud_pct


def _obtener_jornada_activa(empleado, ahora=None):
    """Retorna (fecha_jornada, registros_jornada) soportando turnos diurnos y turnos nocturnos
    que inician en la tarde/noche y concluyen a la mañana siguiente.
    """
    ahora = ahora or timezone.now()
    hoy = timezone.localdate(ahora)

    # 1. Buscar la última entrada laboral registrada dentro del umbral de apertura (máx 24h)
    limite_apertura = ahora - timedelta(hours=_MAX_TURNO_ABIERTO_HORAS)
    ultima_entrada = AsistenciaEmpleado.objects.filter(
        empleado=empleado,
        tipo='entrada_laboral',
        fecha_hora__gte=limite_apertura
    ).order_by('-fecha_hora').first()

    if ultima_entrada:
        # Verificar si esta entrada ya tuvo su salida laboral posterior
        salida_cierre = AsistenciaEmpleado.objects.filter(
            empleado=empleado,
            tipo='salida_laboral',
            fecha_hora__gt=ultima_entrada.fecha_hora
        ).order_by('fecha_hora').first()

        if not salida_cierre:
            # JORNADA ACTIVA EN CURSO (nocturna o diurna sin cerrar)
            registros_abiertos = list(
                AsistenciaEmpleado.objects.filter(
                    empleado=empleado,
                    fecha_hora__gte=ultima_entrada.fecha_hora
                ).order_by('fecha_hora')
            )
            fecha_jornada = timezone.localdate(ultima_entrada.fecha_hora)
            return fecha_jornada, registros_abiertos
        else:
            # La jornada ya fue cerrada con salida_laboral.
            # Si se cerró hace menos de 2 horas (ej. al marcar salida matutina),
            # mostramos el resumen de la jornada recién finalizada.
            if (ahora - salida_cierre.fecha_hora) <= timedelta(hours=2):
                registros_cerrados = list(
                    AsistenciaEmpleado.objects.filter(
                        empleado=empleado,
                        fecha_hora__gte=ultima_entrada.fecha_hora,
                        fecha_hora__lte=salida_cierre.fecha_hora
                    ).order_by('fecha_hora')
                )
                fecha_jornada = timezone.localdate(ultima_entrada.fecha_hora)
                return fecha_jornada, registros_cerrados

    # 2. Si no hay jornada abierta ni recién finalizada, retornar registros del día de hoy
    registros_hoy = list(
        AsistenciaEmpleado.objects.filter(empleado=empleado, fecha=hoy).order_by('fecha_hora')
    )
    return hoy, registros_hoy


def _jornada_del_dia_cerrada(empleado, fecha_dia):
    """True si el empleado ya registró una Salida Laboral en la jornada de esa fecha.
    Bloquea nuevas checadas del mismo día hasta que RH elimine la asistencia en sistema.
    """
    return AsistenciaEmpleado.objects.filter(
        empleado=empleado,
        fecha=fecha_dia,
        tipo='salida_laboral',
    ).exists()


def _obtener_estado_jornada(registros_hoy, dia_cerrado=False):
    """Determina estado actual de la jornada, siguiente acción sugerida y acciones permitidas."""
    ultimo_registro = registros_hoy[-1] if registros_hoy else None

    if dia_cerrado and (not ultimo_registro or ultimo_registro.tipo == 'salida_laboral'):
        hora_cierre = (
            timezone.localtime(ultimo_registro.fecha_hora).strftime('%H:%M')
            if ultimo_registro else '--:--'
        )
        return (
            'dia_cerrado',
            f'Jornada del día registrada ({hora_cierre})',
            None,
            set(),
            ultimo_registro,
        )

    if not ultimo_registro:
        return (
            'sin_iniciar',
            'Sin iniciar jornada',
            'entrada_laboral',
            {'entrada_laboral'},
            ultimo_registro,
        )
    if ultimo_registro.tipo == 'entrada_laboral':
        return (
            'en_jornada',
            'En jornada laboral',
            'salida_laboral',
            {'salida_comer', 'salida_laboral'},
            ultimo_registro,
        )
    if ultimo_registro.tipo == 'salida_comer':
        return (
            'en_comida',
            'En horario de comida',
            'regreso_comer',
            {'regreso_comer'},
            ultimo_registro,
        )
    if ultimo_registro.tipo == 'regreso_comer':
        return (
            'en_jornada',
            'En jornada laboral',
            'salida_laboral',
            {'salida_laboral'},
            ultimo_registro,
        )
    # salida_laboral:
    # La jornada finalizó, pero permitimos 'entrada_laboral' para iniciar el siguiente turno (ej. noche siguiente)
    hora_cierre = timezone.localtime(ultimo_registro.fecha_hora).strftime('%H:%M')
    return (
        'finalizada',
        f'Jornada finalizada ({hora_cierre})',
        'entrada_laboral',
        {'entrada_laboral'},
        ultimo_registro,
    )


def _mensaje_movimiento_no_permitido(estado_jornada, tipo):
    if estado_jornada == 'dia_cerrado':
        return ('Ya registraste tu jornada completa del día. No es posible volver a checar; '
                'solicita a Recursos Humanos eliminar tu asistencia en sistema para registrar nuevamente.')
    if estado_jornada == 'sin_iniciar':
        return 'Primero debes registrar tu Entrada Laboral antes de marcar comida o salida.'
    if estado_jornada == 'en_comida':
        return 'Estás en horario de comida. Primero debes registrar "Entrar de Comer".'
    if estado_jornada == 'finalizada' and tipo != 'entrada_laboral':
        return 'Tu jornada anterior ya fue finalizada. Registra Entrada Laboral para comenzar un nuevo turno.'
    if tipo == 'entrada_laboral' and estado_jornada in ('en_jornada', 'en_comida'):
        return 'Ya te encuentras dentro de una jornada laboral activa. Marca tu salida para concluirla.'
    return 'Este movimiento no corresponde al estado actual de tu jornada.'


_AVISO_PRIVACIDAD_BIOMETRICO_VERSION = 'v1.0-LFPDPPP'


def _construir_aviso_privacidad_biometrico(empresa):
    """Genera el texto íntegro del Aviso de Privacidad y Consentimiento Biométrico (LFPDPPP)."""
    nombre_emp = (getattr(empresa, 'nombre', '') or 'LA EMPRESA').strip()
    rfc_emp = (getattr(empresa, 'rfc', '') or 'N/D').strip()
    correo_emp = (getattr(empresa, 'correo_contacto', '') or 'recursoshumanos@empresa.com').strip()
    partes_dir = [
        p for p in [
            getattr(empresa, 'calle', ''),
            f"No. {getattr(empresa, 'numero', '')}" if getattr(empresa, 'numero', '') else '',
            getattr(empresa, 'colonia', ''),
            getattr(empresa, 'municipio', '') or getattr(empresa, 'ciudad', ''),
            getattr(empresa, 'estado', ''),
            f"C.P. {getattr(empresa, 'cp', '')}" if getattr(empresa, 'cp', '') else '',
        ] if str(p or '').strip()
    ]
    domicilio_emp = ', '.join(str(p).strip() for p in partes_dir) if partes_dir else 'Domicilio fiscal registrado de la empresa'

    return (
        f"AVISO DE PRIVACIDAD INTEGRAL Y CONSENTIMIENTO EXPRESO PARA EL TRATAMIENTO DE DATOS PERSONALES BIOMÉTRICOS "
        f"(VERSIÓN {_AVISO_PRIVACIDAD_BIOMETRICO_VERSION})\n\n"
        f"I. IDENTIDAD Y DOMICILIO DEL RESPONSABLE.\n"
        f"{nombre_emp} (en lo sucesivo, 'EL RESPONSABLE'), con Registro Federal de Contribuyentes (RFC) {rfc_emp} "
        f"y domicilio en {domicilio_emp}, es responsable del uso, resguardo y protección de sus datos personales, "
        f"incluidos los datos personales sensibles de carácter biométrico, de conformidad con la Ley Federal de "
        f"Protección de Datos Personales en Posesión de los Particulares (LFPDPPP), su Reglamento y los Lineamientos "
        f"del Aviso de Privacidad aplicables.\n\n"
        f"II. DATOS PERSONALES Y DATOS BIOMÉTRICOS SENSIBLES RECABADOS.\n"
        f"Para el cumplimiento estricto de la relación laboral, EL RESPONSABLE recabará exclusivamente:\n"
        f"1. Datos biométricos faciales (artículos 3 fracción VI y 9 de la LFPDPPP): una (1) fotografía facial de "
        f"referencia única y su correspondiente vector o descriptor matemático facial (128 dimensiones), así como "
        f"validación de prueba de vida en tiempo real al momento de registrar entrada o salida laboral.\n"
        f"2. Datos de geolocalización y dispositivo: coordenadas GPS (latitud, longitud y precisión) capturadas única "
        f"y exclusivamente en el instante de la checada, dirección IP, navegador/dispositivo y token identificador "
        f"del equipo móvil vinculado.\n"
        f"EL RESPONSABLE no realiza rastreo GPS continuo fuera del acto de registro de asistencia.\n\n"
        f"III. FINALIDADES PRIMARIAS DEL TRATAMIENTO.\n"
        f"Sus datos biométricos y de asistencia serán tratados única y exclusivamente para las siguientes finalidades "
        f"primarias, necesarias para la existencia, mantenimiento y cumplimiento de la relación laboral:\n"
        f"a) Verificar de manera inequívoca la identidad del trabajador en el reloj checador digital y prevenir "
        f"suplantaciones de identidad;\n"
        f"b) Llevar el registro fehaciente de entradas, salidas, pausas de comida, retardos, faltas, días de descanso "
        f"y tiempo extraordinario conforme a los artículos 24, 25, 66, 67, 68 y 804 de la Ley Federal del Trabajo (LFT);\n"
        f"c) Integrar el expediente laboral digital y atender requerimientos o inspecciones de la Secretaría del Trabajo "
        f"y Previsión Social (STPS), IMSS, INFONAVIT u otras autoridades competentes; y\n"
        f"d) Calcular percepciones, incidencias y nómina correspondiente.\n"
        f"No existen finalidades secundarias, publicitarias ni mercadotécnicas.\n\n"
        f"IV. CONSENTIMIENTO EXPRESO Y POR ESCRITO (ART. 9 LFPDPPP).\n"
        f"De conformidad con el artículo 9 de la LFPDPPP, el tratamiento de datos personales sensibles requiere el "
        f"consentimiento expreso y por escrito de su titular. Al marcar la casilla de aceptación y continuar con su "
        f"enrolamiento facial, usted manifiesta su consentimiento libre, específico, informado e inequívoco, quedando "
        f"registrada electrónicamente la fecha, hora exacta, dirección IP, dispositivo y versión de este Aviso.\n\n"
        f"V. TRANSFERENCIAS Y CONFIDENCIALIDAD.\n"
        f"EL RESPONSABLE no vende, cede ni comercializa sus datos biométricos con terceros. Únicamente podrán ser "
        f"transferidos sin requerir consentimiento adicional en los supuestos previstos por el artículo 37 de la LFPDPPP "
        f"(por ejemplo, a autoridades laborales, fiscales o judiciales mediante requerimiento legal fundado y motivado).\n\n"
        f"VI. MEDIDAS DE SEGURIDAD Y PLAZO DE CONSERVACIÓN.\n"
        f"Los datos biométricos se almacenan bajo controles de acceso restringido, autenticación de sesión y resguardo "
        f"en infraestructura controlada por EL RESPONSABLE. Se conservarán únicamente durante la vigencia de la relación "
        f"laboral y durante los plazos legales de conservación documental exigidos por la LFT y el Código Fiscal de la "
        f"Federación, tras lo cual serán bloqueados y suprimidos de forma segura.\n\n"
        f"VII. DERECHOS ARCO Y REVOCACIÓN DEL CONSENTIMIENTO.\n"
        f"Usted tiene derecho a Acceder, Rectificar, Cancelar u Oponerse al tratamiento de sus datos personales (Derechos "
        f"ARCO), así como a revocar su consentimiento, enviando una solicitud por escrito al área de Recursos Humanos "
        f"al correo electrónico {correo_emp}, acreditando su identidad (nombre completo, número de empleado e identificación "
        f"oficial) y describiendo con claridad su petición. EL RESPONSABLE responderá en un plazo máximo de veinte (20) "
        f"días hábiles y, de resultar procedente, hará efectiva la medida dentro de los quince (15) días hábiles "
        f"siguientes, conforme a los artículos 28 al 34 de la LFPDPPP. Asimismo, si considera que su derecho a la "
        f"protección de datos ha sido vulnerado, puede acudir ante la autoridad garante competente.\n\n"
        f"VIII. MODIFICACIONES AL AVISO DE PRIVACIDAD.\n"
        f"Cualquier cambio sustancial al presente Aviso será notificado oportunamente a través del portal del colaborador "
        f"o por escrito en el centro de trabajo."
    )


@login_required(login_url='/login/')
def portal_asistencias_empleado(request):
    """Vista móvil simplificada (Reloj Checador) exclusiva para empleados."""
    empleado = getattr(request.user, 'empleado', None)
    if not empleado:
        return redirect('dashboard_inicio')

    empresa = empleado.empresa
    hoy = timezone.localdate()
    fecha_jornada, registros_hoy = _obtener_jornada_activa(empleado)
    tipos_registrados = {r.tipo for r in registros_hoy}
    (
        estado_jornada,
        estado_texto,
        siguiente_sugerido,
        acciones_permitidas,
        ultimo_registro,
    ) = _obtener_estado_jornada(registros_hoy, dia_cerrado=_jornada_del_dia_cerrada(empleado, hoy))

    hace_7_dias = hoy - timedelta(days=7)
    historial_qs = AsistenciaEmpleado.objects.filter(
        empleado=empleado,
        fecha__gte=hace_7_dias
    )
    resumen_reciente, _ = _agrupar_asistencias_por_dia(historial_qs)

    bloqueo_ausencia_titulo = ''
    bloqueo_ausencia_detalle = ''
    ausencia_hoy = AusenciaEmpleado.objects.filter(
        empleado=empleado,
        estado='aprobada',
        fecha_inicio__lte=hoy,
        fecha_fin__gte=hoy,
    ).order_by('-id').first()
    if ausencia_hoy and _es_dia_descanso_empleado(empresa, empleado, hoy):
        ausencia_hoy = None

    if empleado.estado in ('vacaciones', 'incapacidades', 'permiso'):
        titulos_estado = {
            'vacaciones': 'Periodo de vacaciones activo.',
            'incapacidades': 'Incapacidad registrada.',
            'permiso': 'Permiso registrado.',
        }
        bloqueo_ausencia_titulo = titulos_estado.get(empleado.estado, 'Ausencia registrada.')
        bloqueo_ausencia_detalle = 'No es posible registrar checadas mientras te encuentres en este estado.'
        acciones_permitidas = []
        siguiente_sugerido = None
    elif empleado.estado != 'activo':
        bloqueo_ausencia_titulo = 'Perfil no activo.'
        bloqueo_ausencia_detalle = 'No es posible registrar checadas porque tu perfil de empleado no se encuentra activo.'
        acciones_permitidas = []
        siguiente_sugerido = None
    elif ausencia_hoy:
        bloqueo_ausencia_titulo = f'{ausencia_hoy.get_tipo_display()} vigente.'
        if ausencia_hoy.fecha_inicio == ausencia_hoy.fecha_fin:
            rango_txt = ausencia_hoy.fecha_inicio.strftime('%d/%m/%Y')
        else:
            rango_txt = f'{ausencia_hoy.fecha_inicio.strftime("%d/%m/%Y")} al {ausencia_hoy.fecha_fin.strftime("%d/%m/%Y")}'
        bloqueo_ausencia_detalle = f'Periodo registrado ({rango_txt}). No es posible checar asistencia durante una ausencia.'
        acciones_permitidas = []
        siguiente_sugerido = None

    return render(request, 'recursos_humanos/portal_asistencias.html', {
        'empresa': empresa,
        'empleado': empleado,
        'hoy': hoy,
        'fecha_jornada': fecha_jornada,
        'registros_hoy': registros_hoy,
        'tipos_registrados': tipos_registrados,
        'ultimo_registro': ultimo_registro,
        'estado_jornada': estado_jornada,
        'estado_texto': estado_texto,
        'siguiente_sugerido': siguiente_sugerido,
        'acciones_permitidas': acciones_permitidas,
        'resumen_reciente': resumen_reciente,
        'bloqueo_ausencia_titulo': bloqueo_ausencia_titulo,
        'bloqueo_ausencia_detalle': bloqueo_ausencia_detalle,
        'consentimiento_biometrico_aceptado': bool(empleado.consentimiento_biometrico_aceptado),
        'aviso_biometrico_version': _AVISO_PRIVACIDAD_BIOMETRICO_VERSION,
        'aviso_biometrico_texto': _construir_aviso_privacidad_biometrico(empresa),
        'tiene_rostro_registrado': bool(
            empleado.descriptor_facial
            and isinstance(empleado.descriptor_facial, list)
            and len(empleado.descriptor_facial) == _FACE_DESCRIPTOR_LEN
        ),
    })


def _resolver_contexto_offline_request(request):
    """Extrae offline_uuid, timestamp real del momento de checada y banderas de sincronización."""
    offline_uuid = (request.POST.get('offline_uuid') or '').strip()[:64] or None
    es_offline = (request.POST.get('sincronizado_offline') or '').strip().lower() in ('1', 'true', 'si', 'yes') or bool(offline_uuid)
    ts_raw = (request.POST.get('offline_timestamp_ms') or '').strip()
    ahora_srv = timezone.now()
    if es_offline and ts_raw:
        try:
            ts_ms = int(float(ts_raw))
            dt_off = datetime.fromtimestamp(ts_ms / 1000.0, tz=dt_timezone.utc)
            if (ahora_srv - timedelta(days=90)) <= dt_off <= (ahora_srv + timedelta(minutes=5)):
                return offline_uuid, True, dt_off, ahora_srv
        except (TypeError, ValueError, OverflowError, OSError):
            pass
    return offline_uuid, es_offline, ahora_srv, (ahora_srv if es_offline else None)


@login_required(login_url='/login/')
@require_POST
def registrar_asistencia_ajax(request):
    """Endpoint AJAX móvil para guardar checada de asistencia (foto frontal en entrada/salida + GPS + hora servidor)."""
    empleado = getattr(request.user, 'empleado', None)
    if not empleado:
        return JsonResponse({'success': False, 'error': 'Tu usuario no está vinculado a un empleado.'}, status=403)

    offline_uuid, sinc_offline, ahora, fecha_sinc = _resolver_contexto_offline_request(request)
    if offline_uuid:
        existente = AsistenciaEmpleado.objects.filter(offline_uuid=offline_uuid).first()
        if existente:
            return JsonResponse({
                'success': True,
                'duplicate': True,
                'message': 'Checada ya sincronizada previamente.',
            })

    if empleado.estado == 'vacaciones':
        return JsonResponse({'success': False, 'error': 'Tu perfil se encuentra actualmente en periodo de vacaciones.'}, status=403)
    if empleado.estado == 'incapacidades':
        return JsonResponse({'success': False, 'error': 'Tu perfil se encuentra actualmente con incapacidad registrada.'}, status=403)
    if empleado.estado == 'permiso':
        return JsonResponse({'success': False, 'error': 'Tu perfil se encuentra actualmente con permiso registrado.'}, status=403)
    if empleado.estado != 'activo':
        return JsonResponse({'success': False, 'error': 'Tu perfil de empleado no se encuentra activo.'}, status=403)

    hoy_local_check = timezone.localdate(ahora)
    ausencia_hoy = AusenciaEmpleado.objects.filter(
        empleado=empleado,
        estado='aprobada',
        fecha_inicio__lte=hoy_local_check,
        fecha_fin__gte=hoy_local_check,
    ).first()
    if ausencia_hoy and not _es_dia_descanso_empleado(empleado.empresa, empleado, hoy_local_check):
        return JsonResponse({
            'success': False,
            'error': f'Tienes registrada una ausencia ({ausencia_hoy.get_tipo_display()}) para el día de hoy.',
        }, status=403)

    tipo = (request.POST.get('tipo') or '').strip()
    tipos_validos = {k for k, _ in AsistenciaEmpleado.TIPO_REGISTRO_CHOICES}
    if tipo not in tipos_validos:
        return JsonResponse({'success': False, 'error': 'Tipo de registro de asistencia inválido.'}, status=400)

    fecha_local, registros_hoy = _obtener_jornada_activa(empleado, ahora)
    dia_cerrado = _jornada_del_dia_cerrada(empleado, timezone.localdate(ahora))
    estado_jornada, _, _, acciones_permitidas, _ = _obtener_estado_jornada(registros_hoy, dia_cerrado=dia_cerrado)
    if tipo not in acciones_permitidas:
        return JsonResponse({
            'success': False,
            'error': _mensaje_movimiento_no_permitido(estado_jornada, tipo)
        }, status=400)

    # Validar GPS obligatorio (en modo offline interior puede omitirse si el navegador no obtuvo fijación)
    lat_raw = (request.POST.get('latitud') or '').strip()
    lng_raw = (request.POST.get('longitud') or '').strip()
    prec_raw = (request.POST.get('precision_gps') or '').strip()

    if not lat_raw or not lng_raw:
        if not sinc_offline:
            return JsonResponse({
                'success': False,
                'error': 'No se pudo obtener tu ubicación GPS. Activa la ubicación y otorga permiso al navegador.'
            }, status=400)
        latitud = None
        longitud = None
    else:
        try:
            latitud = Decimal(lat_raw).quantize(Decimal('0.0000001'))
            longitud = Decimal(lng_raw).quantize(Decimal('0.0000001'))
            if not (-90 <= latitud <= 90) or not (-180 <= longitud <= 180):
                raise ValueError('Coordenadas fuera de rango')
        except (InvalidOperation, ValueError):
            if not sinc_offline:
                return JsonResponse({'success': False, 'error': 'Las coordenadas GPS recibidas no son válidas.'}, status=400)
            latitud = None
            longitud = None

    precision_gps = None
    if prec_raw:
        try:
            precision_gps = round(float(prec_raw), 1)
        except (TypeError, ValueError):
            precision_gps = None

    # Prevenir doble clic accidental en los últimos 30 segundos
    reciente = AsistenciaEmpleado.objects.filter(
        empleado=empleado,
        tipo=tipo,
        fecha_hora__gte=ahora - timedelta(seconds=30)
    ).exists()
    if reciente:
        return JsonResponse({
            'success': False,
            'error': 'Este registro ya acaba de guardarse hace unos segundos.'
        }, status=409)

    # Validar dispositivo vinculado ANTES de procesar biometría o enrolamiento
    user_agent = (request.META.get('HTTP_USER_AGENT') or '')[:255]
    dispositivo_nombre = _resumir_dispositivo(request.POST.get('dispositivo_nombre'), user_agent)
    token_presentado = _leer_token_dispositivo_request(request, empleado)

    if empleado.dispositivo_token:
        if token_presentado != empleado.dispositivo_token:
            return JsonResponse({
                'success': False,
                'error': 'Este teléfono no está vinculado a tu cuenta. Si cambiaste de celular o usas otro navegador, solicita a Recursos Humanos desvincular tu dispositivo anterior.'
            }, status=403)
        token_final = empleado.dispositivo_token
        vincular_dispositivo_nuevo = False
    else:
        token_final = uuid.uuid4().hex
        vincular_dispositivo_nuevo = True

    # Verificación biométrica facial obligatoria para Entrada Laboral y Salida Laboral
    requiere_biometria = tipo in ('entrada_laboral', 'salida_laboral')
    verificacion_facial = False
    similitud_facial = None
    prueba_vida_superada = False
    es_enrolamiento_inicial = False
    foto_referencia_nueva = None
    descriptor_nuevo = None

    if requiere_biometria:
        liveness_ok = (request.POST.get('liveness_verified') or '').strip().lower() in ('1', 'true', 'si', 'yes')
        if not liveness_ok:
            return JsonResponse({
                'success': False,
                'error': 'Debes completar la prueba de vida frente a la cámara para validar tu identidad.'
            }, status=400)

        descriptor_actual = _parsear_descriptor_facial(request.POST.get('face_descriptor'))
        if descriptor_actual is None:
            return JsonResponse({
                'success': False,
                'error': 'No se pudo analizar tu rostro correctamente. Colócate de frente con buena iluminación e intenta de nuevo.'
            }, status=400)

        descriptor_guardado = _parsear_descriptor_facial(empleado.descriptor_facial)

        if descriptor_guardado is None:
            # PRIMER REGISTRO (ENROLAMIENTO ÚNICO): exige aceptación del Aviso de Privacidad Biométrico
            consent_ok = (request.POST.get('consentimiento_biometrico_aceptado') or '').strip().lower() in ('1', 'true', 'si', 'yes')
            if not consent_ok and not empleado.consentimiento_biometrico_aceptado:
                return JsonResponse({
                    'success': False,
                    'error': 'Debes leer y aceptar el Aviso de Privacidad Biométrico antes de registrar tu rostro.'
                }, status=400)

            # guarda 1 sola foto de referencia + firma facial en Empleado
            foto_file = request.FILES.get('foto')
            if not foto_file and request.POST.get('foto_base64'):
                try:
                    foto_file = _decodificar_foto_base64(
                        request.POST.get('foto_base64'),
                        f"rostro_emp_{empleado.id}"
                    )
                except Exception:
                    foto_file = None

            if not foto_file:
                return JsonResponse({
                    'success': False,
                    'error': 'Para tu primer registro es necesario capturar tu foto facial única de referencia.'
                }, status=400)

            ext = foto_file.name.rsplit('.', 1)[-1].lower() if hasattr(foto_file, 'name') and '.' in foto_file.name else 'jpg'
            nombre_base = f"rostro_emp_{empleado.id}_{timezone.localtime(ahora).strftime('%Y%m%d_%H%M%S')}.{ext}"
            foto_referencia_nueva = _optimizar_foto_asistencia(foto_file, nombre_base)
            descriptor_nuevo = descriptor_actual
            es_enrolamiento_inicial = True
            verificacion_facial = True
            similitud_facial = 100.0
            prueba_vida_superada = True
        else:
            # VERIFICACIÓN ESTRICTA CONTRA FIRMA FACIAL GUARDADA (0 bytes de foto nueva en disco)
            coincide, distancia, similitud_pct = _comparar_descriptores_faciales(descriptor_actual, descriptor_guardado)
            if not coincide:
                return JsonResponse({
                    'success': False,
                    'face_mismatch': True,
                    'similitud_facial': similitud_pct,
                    'error': (
                        f'El rostro no coincide con el perfil registrado para tu cuenta (similitud: {similitud_pct:.0f}%). '
                        'Intenta con mejor iluminación, mirando de frente y sin lentes oscuros o cubrebocas.'
                    )
                }, status=403)
            verificacion_facial = True
            similitud_facial = similitud_pct
            prueba_vida_superada = True

    with transaction.atomic():
        campos_emp = []
        if vincular_dispositivo_nuevo:
            empleado.dispositivo_token = token_final
            empleado.dispositivo_nombre = dispositivo_nombre
            empleado.dispositivo_vinculado_en = ahora
            campos_emp.extend(['dispositivo_token', 'dispositivo_nombre', 'dispositivo_vinculado_en'])
        elif dispositivo_nombre and dispositivo_nombre != empleado.dispositivo_nombre:
            empleado.dispositivo_nombre = dispositivo_nombre
            campos_emp.append('dispositivo_nombre')

        if es_enrolamiento_inicial and descriptor_nuevo is not None:
            if empleado.foto_referencia:
                try:
                    empleado.foto_referencia.delete(save=False)
                except Exception:
                    pass
            empleado.foto_referencia = foto_referencia_nueva
            empleado.descriptor_facial = descriptor_nuevo
            empleado.rostro_registrado_en = ahora
            campos_emp.extend(['foto_referencia', 'descriptor_facial', 'rostro_registrado_en'])

        consent_ok = (request.POST.get('consentimiento_biometrico_aceptado') or '').strip().lower() in ('1', 'true', 'si', 'yes')
        if (consent_ok or es_enrolamiento_inicial) and not empleado.consentimiento_biometrico_aceptado:
            empleado.consentimiento_biometrico_aceptado = True
            empleado.consentimiento_biometrico_fecha = ahora
            empleado.consentimiento_biometrico_ip = _obtener_ip_cliente(request)
            empleado.consentimiento_biometrico_user_agent = user_agent
            empleado.consentimiento_biometrico_version = _AVISO_PRIVACIDAD_BIOMETRICO_VERSION
            empleado.consentimiento_biometrico_texto = _construir_aviso_privacidad_biometrico(empleado.empresa)
            campos_emp.extend([
                'consentimiento_biometrico_aceptado',
                'consentimiento_biometrico_fecha',
                'consentimiento_biometrico_ip',
                'consentimiento_biometrico_user_agent',
                'consentimiento_biometrico_version',
                'consentimiento_biometrico_texto',
            ])

        if campos_emp:
            empleado.save(update_fields=campos_emp)

        registro = AsistenciaEmpleado.objects.create(
            empresa=empleado.empresa,
            empleado=empleado,
            sucursal=empleado.sucursal,
            tipo=tipo,
            fecha=fecha_local,
            fecha_hora=ahora,
            latitud=latitud,
            longitud=longitud,
            precision_gps=precision_gps,
            foto=None,
            verificacion_facial=verificacion_facial,
            similitud_facial=similitud_facial,
            prueba_vida_superada=prueba_vida_superada,
            ip_address=_obtener_ip_cliente(request),
            user_agent=user_agent,
            dispositivo_token=token_final,
            dispositivo_nombre=dispositivo_nombre,
            offline_uuid=offline_uuid,
            sincronizado_offline=sinc_offline,
            fecha_sincronizacion=fecha_sinc,
        )

    signed_device_token = _firmar_token_dispositivo(empleado.id, token_final)
    hora_local = timezone.localtime(registro.fecha_hora)
    if es_enrolamiento_inicial:
        msg_ok = f'Rostro registrado como referencia única y {registro.get_tipo_display()} guardada a las {hora_local.strftime("%H:%M:%S")}.'
    elif verificacion_facial and similitud_facial is not None:
        msg_ok = f'{registro.get_tipo_display()} verificada ({similitud_facial:.0f}%) y registrada a las {hora_local.strftime("%H:%M:%S")}.'
    else:
        msg_ok = f'{registro.get_tipo_display()} registrada a las {hora_local.strftime("%H:%M:%S")}.'

    resp = JsonResponse({
        'success': True,
        'message': msg_ok,
        'es_enrolamiento_inicial': es_enrolamiento_inicial,
        'tiene_rostro_registrado': True if (es_enrolamiento_inicial or empleado.descriptor_facial) else False,
        'signed_device_token': signed_device_token,
        'dispositivo_nombre': dispositivo_nombre,
        'dispositivo_token_corto': token_final[:8].upper(),
        'registro': {
            'id': registro.id,
            'tipo': registro.tipo,
            'tipo_display': registro.get_tipo_display(),
            'fecha': hora_local.strftime('%d/%m/%Y'),
            'hora': hora_local.strftime('%H:%M:%S'),
            'latitud': str(registro.latitud),
            'longitud': str(registro.longitud),
            'precision_gps': registro.precision_gps,
            'foto_url': '',
            'verificacion_facial': registro.verificacion_facial,
            'similitud_facial': registro.similitud_facial,
        }
    })
    resp.set_cookie(
        _cookie_dispositivo_name(empleado.id),
        signed_device_token,
        max_age=60 * 60 * 24 * 365 * 5,
        httponly=True,
        samesite='Lax',
        secure=request.is_secure(),
    )
    return resp



def _parsear_rango_fechas(request):
    hoy = timezone.localdate()
    inicio_default = hoy.replace(day=1)

    fecha_inicio_str = (request.GET.get('fecha_inicio') or '').strip()
    fecha_fin_str = (request.GET.get('fecha_fin') or '').strip()

    try:
        fecha_inicio = datetime.strptime(fecha_inicio_str, '%Y-%m-%d').date() if fecha_inicio_str else inicio_default
    except ValueError:
        fecha_inicio = inicio_default

    try:
        fecha_fin = datetime.strptime(fecha_fin_str, '%Y-%m-%d').date() if fecha_fin_str else hoy
    except ValueError:
        fecha_fin = hoy

    if fecha_inicio > fecha_fin:
        fecha_inicio, fecha_fin = fecha_fin, fecha_inicio
    return fecha_inicio, fecha_fin


@login_required(login_url='/login/')
@_require_any_hr_permission([('empleados', 'ver_asistencias'), ('asistencias', 'ver_historial')])
def asistencias_empleado_detalle(request, id):
    """Vista administrativa de control de asistencias por empleado dentro de Obligaciones Patronales -> Empleados."""
    empresa_actual = get_empresa_actual(request)
    empleado = get_object_or_404(
        Empleado.objects.select_related('sucursal', 'usuario', 'contratista', 'beneficiario', 'tipo_turno'),
        id=id,
        empresa=empresa_actual
    )

    fecha_inicio, fecha_fin = _parsear_rango_fechas(request)

    registros_qs = AsistenciaEmpleado.objects.filter(
        empresa=empresa_actual,
        empleado=empleado,
        fecha__gte=fecha_inicio,
        fecha__lte=fecha_fin
    )

    resumen_dias, total_segundos = _agrupar_asistencias_por_dia(registros_qs)
    total_horas_str = _formatear_duracion(timedelta(seconds=total_segundos))
    config_jornada = ConfiguracionJornadaLaboral.para_empresa(empresa_actual)
    turno_emp = _resolver_tipo_turno_empleado(empleado, empresa_actual)
    _aplicar_calculo_jornada_dias(resumen_dias, config_jornada, tipo_turno=turno_emp)

    # Exportación a Excel si se solicita
    if request.GET.get('export') == 'excel':
        if not (
            user_has_hr_permission(request, 'empleados', 'exportar_excel_asistencias')
            or user_has_hr_permission(request, 'asistencias', 'exportador_asistencias')
        ):
            messages.error(request, 'No cuentas con permiso para exportar asistencias a Excel.')
            return redirect(f"{request.path}?fecha_inicio={fecha_inicio:%Y-%m-%d}&fecha_fin={fecha_fin:%Y-%m-%d}")
        return _exportar_asistencias_excel(empleado, resumen_dias, fecha_inicio, fecha_fin, total_horas_str, config_jornada=config_jornada)

    solicitudes_cambio = list(
        SolicitudCambioAsistencia.objects.filter(
            empresa=empresa_actual,
            empleado=empleado
        ).select_related('solicitado_por').order_by('-fecha_solicitud', '-id')
    )
    pendientes_por_fecha = {}
    aprobadas_por_fecha = defaultdict(int)
    for sol in solicitudes_cambio:
        if sol.estado == 'pendiente':
            pendientes_por_fecha[sol.fecha_original] = sol
        elif sol.estado == 'aprobada':
            aprobadas_por_fecha[sol.fecha_destino] += 1
            if sol.fecha_original != sol.fecha_destino:
                aprobadas_por_fecha[sol.fecha_original] += 1

    for dia in resumen_dias:
        f = dia['fecha']
        dia['solicitud_pendiente'] = pendientes_por_fecha.get(f)
        dia['cambios_aprobados_count'] = aprobadas_por_fecha.get(f, 0)

    solicitudes_pendientes_count = sum(1 for s in solicitudes_cambio if s.estado == 'pendiente')
    solicitudes_aprobadas_count = sum(1 for s in solicitudes_cambio if s.estado == 'aprobada')

    return render(request, 'recursos_humanos/asistencias_empleado.html', {
        'empresa': empresa_actual,
        'empleado': empleado,
        'resumen_dias': resumen_dias,
        'fecha_inicio': fecha_inicio.strftime('%Y-%m-%d'),
        'fecha_fin': fecha_fin.strftime('%Y-%m-%d'),
        'total_dias': len(resumen_dias),
        'total_horas_str': total_horas_str,
        'total_registros': registros_qs.count(),
        'solicitudes_cambio': solicitudes_cambio,
        'solicitudes_pendientes_count': solicitudes_pendientes_count,
        'solicitudes_aprobadas_count': solicitudes_aprobadas_count,
    })


_ESTADOS_REPORTE_PERMITIDOS = ('activo', 'vacaciones', 'incapacidades', 'permiso')
_ESTADOS_REPORTE_LABELS = {
    'activo': 'Activo',
    'vacaciones': 'Vacaciones',
    'incapacidades': 'Incapacidades',
    'permiso': 'Permiso',
}

_ASISTENCIA_EXCEL_HEADERS_ASISTENCIAS = [
    # 1. Datos del empleado (Negrito / Charcoal)
    "No. Empleado",
    "Nombre del Trabajador",
    "CURP",
    "RFC",
    "Puesto",
    "Departamento",
    "Estado",
    # 2. Datos de registro y checadas (Azulito / Teal)
    "Dispositivo",
    "ID Dispositivo",
    "IP Registrada",
    "Fecha de Entrada",
    "Entrada Laboral",
    "Ubicación Entrada",
    "Salida a Comer",
    "Ubicación Salida Comer",
    "Regreso de Comer",
    "Ubicación Regreso Comer",
    "Fecha de Salida",
    "Salida Laboral",
    "Ubicación Salida",
    "Tipo de Turno",
    # 3. Horas brutas y netas (Negrito / Charcoal)
    "Tiempo Comida",
    "Horas Brutas",
    "Horas Netas",
]

_ASISTENCIA_EXCEL_HEADERS_HORAS_EXTRAS = [
    # 1. Datos del empleado (Negrito / Charcoal)
    "No. Empleado",
    "Nombre del Trabajador",
    "CURP",
    "RFC",
    "Puesto",
    "Departamento",
    "Estado",
    # 2. Datos de registro y checadas hasta Tipo de Turno (Azulito / Teal)
    "Dispositivo",
    "ID Dispositivo",
    "IP Registrada",
    "Fecha de Entrada",
    "Entrada Laboral",
    "Ubicación Entrada",
    "Salida a Comer",
    "Ubicación Salida Comer",
    "Regreso de Comer",
    "Ubicación Regreso Comer",
    "Fecha de Salida",
    "Salida Laboral",
    "Ubicación Salida",
    "Tipo de Turno",
    "Inicio de Semana",
    # 3. Horas extras semanales (Negrito / Charcoal)
    "Horas Ordinarias",
    "Horas Extras al Día",
    "Horas Dobles",
    "Horas Triples",
    "Total Extras",
    "Horas Excedentes",
]

_DARK_HEADERS_ASISTENCIAS = {
    "No. Empleado",
    "Nombre del Trabajador",
    "CURP",
    "RFC",
    "Puesto",
    "Departamento",
    "Estado",
    "Tiempo Comida",
    "Horas Brutas",
    "Horas Netas",
}

_DARK_HEADERS_HORAS_EXTRAS = {
    "No. Empleado",
    "Nombre del Trabajador",
    "CURP",
    "RFC",
    "Puesto",
    "Departamento",
    "Estado",
    "Inicio de Semana",
    "Horas Ordinarias",
    "Horas Extras al Día",
    "Horas Dobles",
    "Horas Triples",
    "Total Extras",
    "Horas Excedentes",
}


def _fmt_horas_jornada(segundos):
    if not segundos or segundos <= 0:
        return '0h 00m'
    return _formatear_duracion(timedelta(seconds=segundos))


def _periodo_key_jornada(fecha_dia, periodo, dia_inicio):
    if periodo == 'diario':
        return fecha_dia
    if periodo == 'quincenal':
        return (fecha_dia.year, fecha_dia.month, 1 if fecha_dia.day <= 15 else 2)
    if periodo == 'mensual':
        return (fecha_dia.year, fecha_dia.month)
    # Semanal anclado en dia_inicio_semana (0=Lunes .. 6=Domingo)
    delta = (fecha_dia.weekday() - dia_inicio) % 7
    return fecha_dia - timedelta(days=delta)


def _resolver_tipo_turno_empleado(emp, empresa=None):
    """
    Resuelve el tipo de turno aplicable con prioridad:
      1. Si el empleado tiene un tipo_turno asignado específicamente, se usa ese.
      2. Si el empleado no tiene tipo_turno asignado, se toma el turno activo de la empresa (prioridad Tipo de Turno).
      3. Si la empresa no tiene ningún tipo de turno activo, retorna None (para usar Configuración Jornada Laboral secundaria).
    """
    if emp and getattr(emp, 'tipo_turno', None):
        return emp.tipo_turno
    empresa_obj = empresa or (getattr(emp, 'empresa', None))
    if empresa_obj:
        return TipoTurno.objects.filter(empresa=empresa_obj, activo=True).order_by('id').first()
    return None


def _resolver_regla_jornada_fecha(empresa, tipo_turno, fecha, config_jornada=None, vigencias_cache=None):
    """Retorna (jornada_diaria_sec, ord_semanal_sec, dias_laborales_set) vigente en una fecha."""
    turno_id = tipo_turno.id if tipo_turno and getattr(tipo_turno, 'id', None) else None
    cache_key = (getattr(empresa, 'id', None), turno_id)
    vigencias = None
    if vigencias_cache is not None and cache_key in vigencias_cache:
        vigencias = vigencias_cache[cache_key]
    elif empresa and getattr(empresa, 'id', None):
        qs = VigenciaJornadaLaboral.objects.filter(empresa=empresa)
        if turno_id:
            qs = qs.filter(tipo_turno_id=turno_id)
        else:
            qs = qs.filter(tipo_turno__isnull=True)
        vigencias = list(qs.order_by('-fecha_inicio_vigencia', '-id'))
        if vigencias_cache is not None:
            vigencias_cache[cache_key] = vigencias

    vigencia = None
    if vigencias and fecha:
        for v in vigencias:
            if v.fecha_inicio_vigencia <= fecha:
                vigencia = v
                break

    if vigencia:
        diaria_sec = max(0, int(round(float(vigencia.jornada_diaria_horas or 8) * 3600)))
        semanal_sec = max(0, int(round(float(vigencia.jornada_semanal_horas or 48) * 3600)))
        dias_set = vigencia.dias_laborales_set
        return diaria_sec, semanal_sec, dias_set

    if tipo_turno:
        diaria_sec = max(0, int(round(float(tipo_turno.jornada_diaria_horas or 8) * 3600)))
        semanal_sec = max(0, int(round(float(tipo_turno.jornada_semanal_horas or 48) * 3600)))
        dias_set = tipo_turno.dias_laborales_set
        return diaria_sec, semanal_sec, dias_set

    semanal_sec = max(0, int(round(float(config_jornada.horas_ordinarias_semanales or 48) * 3600))) if config_jornada else 48 * 3600
    dias_set = config_jornada.dias_laborales_set if config_jornada and hasattr(config_jornada, 'dias_laborales_set') else {0, 1, 2, 3, 4, 5}
    if config_jornada and getattr(config_jornada, 'jornada_total_diaria', None) is not None:
        diaria_sec = max(0, int(round(float(config_jornada.jornada_total_diaria) * 3600)))
    else:
        dias_cnt = max(1, len(dias_set))
        diaria_sec = int(round(semanal_sec / dias_cnt)) if semanal_sec > 0 else 8 * 3600
    return diaria_sec, semanal_sec, dias_set


def _es_dia_descanso_empleado(empresa, empleado, fecha, config_jornada=None, vigencias_cache=None):
    """Indica si `fecha` es día de descanso programado según el turno/vigencia del empleado."""
    if not fecha:
        return False
    turno_emp = getattr(empleado, 'tipo_turno', None)
    _, _, dias_set = _resolver_regla_jornada_fecha(
        empresa,
        turno_emp,
        fecha,
        config_jornada=config_jornada,
        vigencias_cache=vigencias_cache,
    )
    return fecha.weekday() not in dias_set


def _contar_dias_ausencia_efectivos(empresa, empleado, fecha_inicio, fecha_fin, config_jornada=None, vigencias_cache=None):
    """Cuenta solo los días laborables dentro de [fecha_inicio, fecha_fin], excluyendo días de descanso."""
    if not fecha_inicio or not fecha_fin or fecha_fin < fecha_inicio:
        return 0
    if vigencias_cache is None:
        vigencias_cache = {}
    if config_jornada is None and empresa and getattr(empresa, 'id', None):
        config_jornada = ConfiguracionJornadaLaboral.objects.filter(empresa=empresa).first()

    dias = 0
    cur = fecha_inicio
    while cur <= fecha_fin:
        if not _es_dia_descanso_empleado(empresa, empleado, cur, config_jornada=config_jornada, vigencias_cache=vigencias_cache):
            dias += 1
        cur += timedelta(days=1)
    return dias


def _aplicar_calculo_jornada_dias(resumen_dias, config_jornada, tipo_turno=None):
    """Clasifica las horas netas de cada día en ordinarias, extras dobles, extras triples y excedentes,
    calculando además la diferencia contra horario programado, cumplimiento porcentual y estatus de la jornada.
    PRIORIDAD:
      1. tipo_turno (específico o activo de la empresa).
      2. config_jornada (parámetros secundarios de jornadas laborales).
    """
    if not resumen_dias:
        return resumen_dias

    if not tipo_turno and config_jornada and getattr(config_jornada, 'empresa', None):
        tipo_turno = TipoTurno.objects.filter(empresa=config_jornada.empresa, activo=True).order_by('id').first()

    if tipo_turno:
        ord_semanal_sec = max(0, int(round(float(tipo_turno.jornada_semanal_horas or 48) * 3600)))
        jornada_diaria_sec = max(0, int(round(float(tipo_turno.jornada_diaria_horas or 8) * 3600)))
        dob_limit_sec = max(0, int(round(float(tipo_turno.horas_dobles or 9) * 3600)))
        tri_limit_sec = max(0, int(round(float(tipo_turno.horas_triples_adicionales or 4) * 3600)))
        val_max_extra = tipo_turno.maximo_horas_extras_diario if tipo_turno.maximo_horas_extras_diario is not None else 4
        max_extra_dia_sec = max(0, int(round(float(val_max_extra) * 3600)))
        max_dias_extra = max(0, int(tipo_turno.maximo_dias_horas_extras if tipo_turno.maximo_dias_horas_extras is not None else 4))
        tolerancia_sec = max(0, int(tipo_turno.tolerancia_entrada_minutos or 0) * 60)
        periodo = 'semanal'
        dia_inicio = int(tipo_turno.inicio_semana or 0) % 7
        turno_nombre = tipo_turno.nombre
    else:
        ord_semanal_sec = max(0, int(round(float(config_jornada.horas_ordinarias_semanales or 48) * 3600))) if config_jornada else 48 * 3600
        if config_jornada and getattr(config_jornada, 'jornada_total_diaria', None) is not None:
            jornada_diaria_sec = max(0, int(round(float(config_jornada.jornada_total_diaria) * 3600)))
        else:
            jornada_diaria_sec = int(round(ord_semanal_sec / 6)) if ord_semanal_sec > 0 else 8 * 3600
        dob_limit_sec = max(0, int(round(float(config_jornada.limite_horas_extras_dobles or 9) * 3600))) if config_jornada else 9 * 3600
        tri_limit_sec = max(0, int(round(float(config_jornada.limite_horas_extras_triples or 4) * 3600))) if config_jornada else 4 * 3600
        val_max_extra = config_jornada.maximo_horas_extras_dia if (config_jornada and config_jornada.maximo_horas_extras_dia is not None) else 5
        max_extra_dia_sec = max(0, int(round(float(val_max_extra) * 3600)))
        max_dias_extra = max(0, int(config_jornada.maximo_dias_horas_extras or 5)) if config_jornada else 5
        tolerancia_sec = max(0, int(config_jornada.minutos_tolerancia or 10) * 60) if config_jornada else 10 * 60
        periodo = (config_jornada.periodo_acumulacion or 'semanal').lower() if config_jornada else 'semanal'
        dia_inicio = int(config_jornada.dia_inicio_semana or 0) % 7 if config_jornada else 0
        turno_nombre = 'General'

    if periodo == 'diario':
        period_ord_limit = ord_semanal_sec if ord_semanal_sec <= 86400 else (ord_semanal_sec // 6)
        period_factor = 1
    elif periodo == 'quincenal':
        period_ord_limit = ord_semanal_sec * 2
        period_factor = 2
    elif periodo == 'mensual':
        period_ord_limit = ord_semanal_sec * 4
        period_factor = 4
    else:
        period_ord_limit = ord_semanal_sec
        period_factor = 1

    period_dob_limit = dob_limit_sec * period_factor
    period_tri_limit = tri_limit_sec * period_factor

    estado_periodos = {}
    vigencias_cache = {}
    empresa_obj = (getattr(tipo_turno, 'empresa', None) if tipo_turno else None) or (getattr(config_jornada, 'empresa', None) if config_jornada else None)
    for dia in sorted(resumen_dias, key=lambda d: d['fecha']):
        diaria_fecha_sec, semanal_fecha_sec, dias_lab_set = _resolver_regla_jornada_fecha(
            empresa_obj, tipo_turno, dia['fecha'], config_jornada=config_jornada, vigencias_cache=vigencias_cache
        )
        if periodo == 'diario':
            dias_cnt = max(1, len(dias_lab_set))
            period_ord_limit_dia = semanal_fecha_sec if semanal_fecha_sec <= 86400 else (semanal_fecha_sec // dias_cnt)
        elif periodo == 'quincenal':
            period_ord_limit_dia = semanal_fecha_sec * 2
        elif periodo == 'mensual':
            period_ord_limit_dia = semanal_fecha_sec * 4
        else:
            period_ord_limit_dia = semanal_fecha_sec

        key = _periodo_key_jornada(dia['fecha'], periodo, dia_inicio)
        st = estado_periodos.setdefault(key, {
            'ord_usado': 0,
            'dob_usado': 0,
            'tri_usado': 0,
            'dias_con_extra': 0,
        })

        es_descanso = dia['fecha'].weekday() not in dias_lab_set
        dia['es_dia_descanso'] = es_descanso
        net_sec = max(0, int(dia.get('segundos_laborados') or 0))
        if es_descanso:
            ord_sec = 0
        else:
            ord_disp = max(0, period_ord_limit_dia - st['ord_usado'])
            ord_sec = min(net_sec, diaria_fecha_sec, ord_disp)
            st['ord_usado'] += ord_sec

        rem_sec = net_sec - ord_sec
        if 0 < rem_sec <= tolerancia_sec:
            rem_sec = 0

        dob_sec = 0
        tri_sec = 0
        exc_sec = 0
        extra_dia_sec = 0

        if rem_sec > 0:
            if max_dias_extra > 0 and st['dias_con_extra'] >= max_dias_extra:
                exc_sec = rem_sec
            else:
                st['dias_con_extra'] += 1
                clasificable_sec = min(rem_sec, max_extra_dia_sec) if max_extra_dia_sec > 0 else rem_sec
                extra_dia_sec = clasificable_sec
                exc_sec = rem_sec - clasificable_sec

                dob_disp = max(0, period_dob_limit - st['dob_usado'])
                dob_sec = min(clasificable_sec, dob_disp)
                st['dob_usado'] += dob_sec

                rem_clas = clasificable_sec - dob_sec
                tri_disp = max(0, period_tri_limit - st['tri_usado'])
                tri_sec = min(rem_clas, tri_disp)
                st['tri_usado'] += tri_sec

                exc_sec += (rem_clas - tri_sec)

        dia['segundos_ordinarios'] = ord_sec
        dia['segundos_extras_dia'] = extra_dia_sec
        dia['segundos_extras_dobles'] = dob_sec
        dia['segundos_extras_triples'] = tri_sec
        dia['segundos_total_extras'] = dob_sec + tri_sec
        dia['segundos_excedentes'] = exc_sec
        dia['horas_ordinarias'] = _fmt_horas_jornada(ord_sec)
        dia['horas_extras_dia'] = _fmt_horas_jornada(extra_dia_sec)
        dia['horas_extras_dobles'] = _fmt_horas_jornada(dob_sec)
        dia['horas_extras_triples'] = _fmt_horas_jornada(tri_sec)
        dia['horas_total_extras'] = _fmt_horas_jornada(dob_sec + tri_sec)
        dia['horas_excedentes'] = _fmt_horas_jornada(exc_sec)

        # Nombre del turno
        if dia.get('es_turno_nocturno') and 'nocturno' not in turno_nombre.lower():
            dia['tipo_turno_nombre'] = f"{turno_nombre} (Nocturno)"
        else:
            dia['tipo_turno_nombre'] = turno_nombre

        # 1. Diferencia "Tiempo trabajado contra programado"
        programado_sec = 0 if dia.get('es_dia_descanso') else diaria_fecha_sec
        diff_sec = net_sec - programado_sec
        if net_sec == 0:
            if programado_sec > 0:
                dia['diferencia_tiempo'] = f"-{_formatear_duracion(timedelta(seconds=programado_sec))}"
            else:
                dia['diferencia_tiempo'] = "0h 00m"
        elif abs(diff_sec) < 60:
            dia['diferencia_tiempo'] = "0h 00m"
        elif diff_sec > 0:
            dia['diferencia_tiempo'] = f"+{_formatear_duracion(timedelta(seconds=diff_sec))}"
        else:
            dia['diferencia_tiempo'] = f"-{_formatear_duracion(timedelta(seconds=abs(diff_sec)))}"

        # 2. Cumplimiento "porcentaje de jornada"
        if programado_sec > 0:
            porc = round((net_sec / programado_sec) * 100, 1)
            dia['cumplimiento_porcentaje'] = f"{porc:.1f}%"
        else:
            dia['cumplimiento_porcentaje'] = "100.0%" if net_sec > 0 else "0.0%"

        # 3. Estatus "normal, excedida o incompleta"
        tiene_entrada = bool(dia.get('entrada_laboral'))
        tiene_salida = bool(dia.get('salida_laboral'))

        if dia.get('es_dia_descanso') and net_sec > 0:
            dia['estatus_jornada'] = "Descanso Laborado"
        elif tiene_entrada and not tiene_salida:
            dia['estatus_jornada'] = "Incompleta"
        elif net_sec == 0:
            dia['estatus_jornada'] = "Incompleta"
        elif net_sec > (programado_sec + tolerancia_sec) or (dob_sec + tri_sec + exc_sec > 0):
            dia['estatus_jornada'] = "Excedida"
        elif net_sec < (programado_sec - tolerancia_sec):
            dia['estatus_jornada'] = "Incompleta"
        else:
            dia['estatus_jornada'] = "Normal"

    return resumen_dias

    return resumen_dias


def _fmt_hora_excel(reg):
    return timezone.localtime(reg.fecha_hora).strftime("%H:%M:%S") if reg else "--"


def _fmt_gps_excel(reg):
    if reg and reg.latitud is not None and reg.longitud is not None:
        return f"{reg.latitud}, {reg.longitud}"
    return "--"


def _fila_dia_asistencia_excel(dia, emp=None, tipo_turno=None):
    """Retorna los datos del día correspondientes a la hoja 1 'Asistencias' (hasta Horas Netas)."""
    fecha_salida = "--"
    if dia.get('salida_laboral'):
        fecha_salida = timezone.localtime(dia['salida_laboral'].fecha_hora).strftime("%d/%m/%Y")

    turno_nombre = dia.get('tipo_turno_nombre')
    if not turno_nombre or turno_nombre == 'General':
        turno = tipo_turno or _resolver_tipo_turno_empleado(emp)
        if turno:
            turno_nombre = turno.nombre
        else:
            turno_nombre = "General"
    if dia.get('es_turno_nocturno') and 'nocturno' not in turno_nombre.lower():
        turno_nombre = f"{turno_nombre} (Nocturno)"

    return [
        dia.get('dispositivo_excel', '--'),
        dia.get('dispositivo_token_corto') or '--',
        dia.get('ips_excel', '--'),
        dia['fecha'].strftime("%d/%m/%Y"),
        _fmt_hora_excel(dia.get('entrada_laboral')),
        _fmt_gps_excel(dia.get('entrada_laboral')),
        _fmt_hora_excel(dia.get('salida_comer')),
        _fmt_gps_excel(dia.get('salida_comer')),
        _fmt_hora_excel(dia.get('regreso_comer')),
        _fmt_gps_excel(dia.get('regreso_comer')),
        fecha_salida,
        _fmt_hora_excel(dia.get('salida_laboral')),
        _fmt_gps_excel(dia.get('salida_laboral')),
        turno_nombre,
        dia.get('tiempo_comida', '--'),
        dia.get('tiempo_bruto', '--'),
        dia.get('tiempo_laborado', '--'),
    ]


def _calcular_semanas_horas_extras(resumen_dias, config_jornada, tipo_turno=None):
    """
    Agrupa los días de asistencia por semana según el día de inicio de semana
    y calcula acumulativamente para la hoja 'Horas Extras':
    PRIORIDAD:
      1. tipo_turno (específico del empleado o turno activo de la empresa).
      2. config_jornada (parámetros secundarios de jornadas laborales).
    """
    if not resumen_dias:
        return []

    if not tipo_turno and config_jornada and getattr(config_jornada, 'empresa', None):
        tipo_turno = TipoTurno.objects.filter(empresa=config_jornada.empresa, activo=True).order_by('id').first()

    if tipo_turno:
        ord_semanal_sec = max(0, int(round(float(tipo_turno.jornada_semanal_horas or 48) * 3600)))
        jornada_diaria_sec = max(0, int(round(float(tipo_turno.jornada_diaria_horas or 8) * 3600)))
        dob_limit_sec = max(0, int(round(float(tipo_turno.horas_dobles or 9) * 3600)))
        tri_limit_sec = max(0, int(round(float(tipo_turno.horas_triples_adicionales or 4) * 3600)))
        val_max_extra = tipo_turno.maximo_horas_extras_diario if tipo_turno.maximo_horas_extras_diario is not None else 4
        max_extra_dia_sec = max(0, int(round(float(val_max_extra) * 3600)))
        max_dias_extra = max(0, int(tipo_turno.maximo_dias_horas_extras if tipo_turno.maximo_dias_horas_extras is not None else 4))
        dia_inicio = int(tipo_turno.inicio_semana or 0) % 7
    else:
        ord_semanal_sec = max(0, int(round(float(config_jornada.horas_ordinarias_semanales or 48) * 3600))) if config_jornada else 48 * 3600
        if config_jornada and getattr(config_jornada, 'jornada_total_diaria', None) is not None:
            jornada_diaria_sec = max(0, int(round(float(config_jornada.jornada_total_diaria) * 3600)))
        else:
            jornada_diaria_sec = int(round(ord_semanal_sec / 6)) if ord_semanal_sec > 0 else 8 * 3600
        dob_limit_sec = max(0, int(round(float(config_jornada.limite_horas_extras_dobles or 9) * 3600))) if config_jornada else 9 * 3600
        tri_limit_sec = max(0, int(round(float(config_jornada.limite_horas_extras_triples or 4) * 3600))) if config_jornada else 4 * 3600
        val_max_extra = config_jornada.maximo_horas_extras_dia if (config_jornada and config_jornada.maximo_horas_extras_dia is not None) else 5
        max_extra_dia_sec = max(0, int(round(float(val_max_extra) * 3600)))
        max_dias_extra = max(0, int(config_jornada.maximo_dias_horas_extras or 5)) if config_jornada else 5
        dia_inicio = int(config_jornada.dia_inicio_semana or 0) % 7 if config_jornada else 0

    dias_semana_nombres = {
        0: 'Lunes',
        1: 'Martes',
        2: 'Miércoles',
        3: 'Jueves',
        4: 'Viernes',
        5: 'Sábado',
        6: 'Domingo',
    }
    dia_inicio_nombre = dias_semana_nombres.get(dia_inicio, 'Lunes')
    dia_fin_nombre = dias_semana_nombres.get((dia_inicio + 6) % 7, 'Domingo')

    semanas_dict = defaultdict(list)
    for dia in sorted(resumen_dias, key=lambda d: d['fecha']):
        delta = (dia['fecha'].weekday() - dia_inicio) % 7
        sem_inicio = dia['fecha'] - timedelta(days=delta)
        sem_fin = sem_inicio + timedelta(days=6)
        semanas_dict[(sem_inicio, sem_fin)].append(dia)

    resultado_semanas = []

    for (sem_inicio, sem_fin), dias_sem in sorted(semanas_dict.items(), key=lambda x: x[0][0]):
        sem_net_sec = 0
        sem_ord_sec = 0
        sem_extra_dia_sec = 0
        sem_dob_sec = 0
        sem_tri_sec = 0
        sem_tot_extras_sec = 0
        sem_exc_sec = 0
        dias_con_extra = 0

        dias_procesados = []
        for dia in sorted(dias_sem, key=lambda d: d['fecha']):
            net_sec = max(0, int(dia.get('segundos_laborados') or 0))
            sem_net_sec += net_sec

            # 1. Horas ordinarias del día: limitadas a la jornada diaria y al saldo semanal ordinario
            ord_disp_sem = max(0, ord_semanal_sec - sem_ord_sec)
            ord_sec = min(net_sec, jornada_diaria_sec, ord_disp_sem)
            sem_ord_sec += ord_sec

            # 2. Exceso del día sobre horas ordinarias
            rem_sec = net_sec - ord_sec

            # 3. Horas extras del día y excedentes según máximo diario y máximo de días
            if rem_sec > 0:
                if max_dias_extra > 0 and dias_con_extra >= max_dias_extra:
                    # Ya superó el máximo de días con horas extras en la semana
                    extra_dia_sec = 0
                    exc_dia_sec = rem_sec
                else:
                    dias_con_extra += 1
                    if max_extra_dia_sec > 0:
                        extra_dia_sec = min(rem_sec, max_extra_dia_sec)
                        exc_dia_sec = rem_sec - extra_dia_sec
                    else:
                        extra_dia_sec = rem_sec
                        exc_dia_sec = 0
            else:
                extra_dia_sec = 0
                exc_dia_sec = 0
            sem_extra_dia_sec += extra_dia_sec

            # 4. Clasificación acumulada semanal en Dobles y Triples
            dob_disp = max(0, dob_limit_sec - sem_dob_sec)
            dob_sec = min(extra_dia_sec, dob_disp)
            sem_dob_sec += dob_sec

            rem_extra = extra_dia_sec - dob_sec
            tri_disp = max(0, tri_limit_sec - sem_tri_sec)
            tri_sec = min(rem_extra, tri_disp)
            sem_tri_sec += tri_sec

            # Excedentes semanales (lo que supere el límite de triples) + excedentes diarios
            exc_extra_sec = rem_extra - tri_sec
            exc_sec = exc_dia_sec + exc_extra_sec
            sem_exc_sec += exc_sec

            tot_extras_sec = dob_sec + tri_sec
            sem_tot_extras_sec += tot_extras_sec

            dia_info = dict(dia)
            dia_info['he_dia_inicio_nombre'] = dia_inicio_nombre
            dia_info['he_ordinarias_str'] = _fmt_horas_jornada(ord_sec)
            dia_info['he_extra_dia_str'] = _fmt_horas_jornada(extra_dia_sec)
            dia_info['he_dobles_str'] = _fmt_horas_jornada(dob_sec)
            dia_info['he_triples_str'] = _fmt_horas_jornada(tri_sec)
            dia_info['he_total_extras_str'] = _fmt_horas_jornada(tot_extras_sec)
            dia_info['he_excedentes_str'] = _fmt_horas_jornada(exc_sec)
            dias_procesados.append(dia_info)

        corte = {
            'semana_inicio': sem_inicio,
            'semana_fin': sem_fin,
            'dia_inicio_nombre': dia_inicio_nombre,
            'dia_fin_nombre': dia_fin_nombre,
            'total_net_str': _fmt_horas_jornada(sem_net_sec),
            'ordinarias_str': _fmt_horas_jornada(sem_ord_sec),
            'extra_dia_str': _fmt_horas_jornada(sem_extra_dia_sec),
            'dobles_str': _fmt_horas_jornada(sem_dob_sec),
            'triples_str': _fmt_horas_jornada(sem_tri_sec),
            'total_extras_str': _fmt_horas_jornada(sem_tot_extras_sec),
            'excedentes_str': _fmt_horas_jornada(sem_exc_sec),
        }
        resultado_semanas.append({
            'dias': dias_procesados,
            'corte': corte,
        })

    return resultado_semanas


def _render_libro_completo_asistencias(
    titulo,
    subtitulo,
    empleados_con_dias,
    config_jornada,
    filename,
    empty_message=None,
    fecha_inicio=None,
    fecha_fin=None,
):
    """
    Genera el libro Excel con 2 hojas:
      1. 'Asistencias': datos diarios hasta Horas Netas (sin columnas posteriores).
      2. 'Horas Extras': datos diarios hasta Tipo de Turno + horas ordinarias y acumulado semanal de horas extras con cortes por semana.
    Considera el estado del empleado:
      - 'activo': genera sus registros de asistencia normalmente.
      - 'vacaciones' / 'incapacidades': muestra ese estado en el reporte (incluso si no tiene checadas en el rango).
      - cualquier otro estado ('inactivo', 'suspendido', 'baja_*'): no genera registros en el reporte.
    """
    wb = openpyxl.Workbook()

    # Hoja 1: Asistencias
    ws1 = wb.active
    ws1.title = "Asistencias"

    # Hoja 2: Horas Extras
    ws2 = wb.create_sheet(title="Horas Extras")

    fill_brand = PatternFill(start_color="00B8B9", end_color="00B8B9", fill_type="solid")
    fill_sub = PatternFill(start_color="1A252F", end_color="1A252F", fill_type="solid")
    fill_corte = PatternFill(start_color="E2E8F0", end_color="E2E8F0", fill_type="solid")
    fill_ausencia_gris = PatternFill(start_color="F1F5F9", end_color="F1F5F9", fill_type="solid")
    font_header = Font(bold=True, color="FFFFFF", size=10)
    font_title = Font(bold=True, size=13, color="1A252F")
    font_sub = Font(size=10, color="475569")
    font_cell = Font(size=10, color="1E293B")
    font_ausencia_gris = Font(size=10, color="64748B", italic=True)
    font_corte = Font(bold=True, size=10, color="0F172A")
    thin_border = Border(
        left=Side(style='thin', color='CBD5E1'),
        right=Side(style='thin', color='CBD5E1'),
        top=Side(style='thin', color='CBD5E1'),
        bottom=Side(style='thin', color='CBD5E1'),
    )

    # --- ENCABEZADOS HOJA 1: ASISTENCIAS ---
    ws1['A1'] = titulo
    ws1['A1'].font = font_title
    ws1['A2'] = subtitulo
    ws1['A2'].font = font_sub

    ws1.append([])
    ws1.append(_ASISTENCIA_EXCEL_HEADERS_ASISTENCIAS)
    header_row = 4
    for col_idx, header_name in enumerate(_ASISTENCIA_EXCEL_HEADERS_ASISTENCIAS, start=1):
        cell = ws1.cell(row=header_row, column=col_idx)
        cell.fill = fill_sub if header_name in _DARK_HEADERS_ASISTENCIAS else fill_brand
        cell.font = font_header
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = thin_border

    # --- ENCABEZADOS HOJA 2: HORAS EXTRAS ---
    ws2['A1'] = f"{titulo} - Horas Extras"
    ws2['A1'].font = font_title
    ws2['A2'] = f"{subtitulo} | Cortes Semanales de Horas Extras"
    ws2['A2'].font = font_sub

    ws2.append([])
    ws2.append(_ASISTENCIA_EXCEL_HEADERS_HORAS_EXTRAS)
    for col_idx, header_name in enumerate(_ASISTENCIA_EXCEL_HEADERS_HORAS_EXTRAS, start=1):
        cell = ws2.cell(row=header_row, column=col_idx)
        cell.fill = fill_sub if header_name in _DARK_HEADERS_HORAS_EXTRAS else fill_brand
        cell.font = font_header
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = thin_border

    filas_sheet1 = []
    filas_sheet2 = []  # Tuplas: (is_corte, row_values)

    dias_semana_nombres = {
        0: 'Lunes',
        1: 'Martes',
        2: 'Miércoles',
        3: 'Jueves',
        4: 'Viernes',
        5: 'Sábado',
        6: 'Domingo',
    }
    fecha_ini_str = fecha_inicio.strftime("%d/%m/%Y") if fecha_inicio else "--"
    fecha_fin_str = fecha_fin.strftime("%d/%m/%Y") if fecha_fin else "--"

    ausencias_por_emp = defaultdict(dict)
    emp_ids_reporte = [emp.id for emp, _ in empleados_con_dias if getattr(emp, 'id', None)]
    if emp_ids_reporte and fecha_inicio and fecha_fin:
        aus_qs = AusenciaEmpleado.objects.filter(
            empleado_id__in=emp_ids_reporte,
            estado='aprobada',
            fecha_inicio__lte=fecha_fin,
            fecha_fin__gte=fecha_inicio,
        ).order_by('fecha_inicio', 'id')
        for aus in aus_qs:
            d_ini_a = max(fecha_inicio, aus.fecha_inicio)
            d_fin_a = min(fecha_fin, aus.fecha_fin)
            cur_a = d_ini_a
            while cur_a <= d_fin_a:
                ausencias_por_emp[aus.empleado_id][cur_a] = aus.tipo
                cur_a += timedelta(days=1)

    for emp, resumen_dias in empleados_con_dias:
        estado_emp = (getattr(emp, 'estado', '') or '').strip().lower()
        if estado_emp not in _ESTADOS_REPORTE_PERMITIDOS:
            continue

        estado_display = _ESTADOS_REPORTE_LABELS.get(estado_emp, emp.get_estado_display())
        turno_emp = _resolver_tipo_turno_empleado(emp, getattr(config_jornada, 'empresa', None) or getattr(emp, 'empresa', None))
        nombre_emp = f"{emp.nombre} {emp.apellido_paterno} {emp.apellido_materno}".strip()
        prefijo = [
            emp.num_empleado or '--',
            nombre_emp or '--',
            emp.curp or '--',
            emp.rfc or '--',
            emp.puesto or '--',
            emp.departamento or '--',
            estado_display,
        ]
        aus_dias_emp = ausencias_por_emp.get(emp.id, {})
        turno_nombre = turno_emp.nombre if turno_emp else "General"
        if turno_emp:
            dia_ini_idx = int(turno_emp.inicio_semana or 0) % 7
        elif config_jornada:
            dia_ini_idx = int(config_jornada.dia_inicio_semana or 0) % 7
        else:
            dia_ini_idx = 0
        dia_ini_nom = dias_semana_nombres.get(dia_ini_idx, 'Lunes')

        if estado_emp in ('vacaciones', 'incapacidades', 'permiso') and not resumen_dias and not aus_dias_emp:
            base_estado_cols = [
                "--", "--", "--",
                fecha_ini_str,
                estado_display,
                "--", "--", "--", "--", "--",
                fecha_fin_str,
                estado_display,
                "--",
                turno_nombre,
            ]
            filas_sheet1.append((True, prefijo + base_estado_cols + ["--", "0h 00m", "0h 00m"]))
            filas_sheet2.append(('ausencia', prefijo + base_estado_cols + [
                dia_ini_nom,
                "0h 00m", "0h 00m", "0h 00m", "0h 00m", "0h 00m", "0h 00m",
            ]))
            continue

        fechas_con_checadas = {d['fecha'] for d in resumen_dias}
        vigencias_aus_cache = {}
        dias_ausencia_sin_checada = sorted(
            d for d in aus_dias_emp.keys()
            if d not in fechas_con_checadas
            and not _es_dia_descanso_empleado(empresa_actual, emp, d, config_jornada=config_jornada, vigencias_cache=vigencias_aus_cache)
        )

        # Llenar datos Hoja 1 (Asistencias + días con ausencia ordenada por fecha)
        items_hoja1 = []
        for dia in resumen_dias:
            items_hoja1.append((dia['fecha'], False, prefijo + _fila_dia_asistencia_excel(dia, emp=emp, tipo_turno=turno_emp)))
        for d_aus in dias_ausencia_sin_checada:
            aus_tipo = aus_dias_emp[d_aus]
            aus_label = _ESTADOS_REPORTE_LABELS.get(aus_tipo, aus_tipo.title())
            prefijo_aus = prefijo[:-1] + [aus_label]
            d_aus_str = d_aus.strftime("%d/%m/%Y")
            base_aus_cols = [
                "--", "--", "--",
                d_aus_str,
                aus_label,
                "--", "--", "--", "--", "--",
                d_aus_str,
                aus_label,
                "--",
                turno_nombre,
            ]
            items_hoja1.append((d_aus, True, prefijo_aus + base_aus_cols + ["--", "0h 00m", "0h 00m"]))

        items_hoja1.sort(key=lambda it: it[0])
        for _, is_aus_row, row_vals in items_hoja1:
            filas_sheet1.append((is_aus_row, row_vals))

        # Calcular y agrupar por semanas para Hoja 2 (Horas Extras)
        semanas = _calcular_semanas_horas_extras(resumen_dias, config_jornada, tipo_turno=turno_emp)
        for sem in semanas:
            for dia in sem['dias']:
                fila_dia_he = prefijo + _fila_dia_asistencia_excel(dia, emp=emp, tipo_turno=turno_emp)[:14] + [
                    dia['he_dia_inicio_nombre'],
                    dia['he_ordinarias_str'],
                    dia['he_extra_dia_str'],
                    dia['he_dobles_str'],
                    dia['he_triples_str'],
                    dia['he_total_extras_str'],
                    dia['he_excedentes_str'],
                ]
                filas_sheet2.append(('normal', fila_dia_he))

            # Fila de Corte Semanal
            corte = sem['corte']
            fila_corte = [
                emp.num_empleado or '--',
                f"CORTE SEMANAL ({corte['dia_inicio_nombre']} {corte['semana_inicio']:%d/%m/%Y} al {corte['dia_fin_nombre']} {corte['semana_fin']:%d/%m/%Y})",
                emp.curp or '--',
                emp.rfc or '--',
                emp.puesto or '--',
                emp.departamento or '--',
                estado_display,
                "--", "--", "--",
                f"{corte['dia_inicio_nombre']} {corte['semana_inicio']:%d/%m/%Y}",
                "--", "--", "--", "--", "--", "--",
                f"{corte['dia_fin_nombre']} {corte['semana_fin']:%d/%m/%Y}",
                "--", "--",
                f"Total Semana: {corte['total_net_str']}",
                corte['dia_inicio_nombre'],
                corte['ordinarias_str'],
                corte['extra_dia_str'],
                corte['dobles_str'],
                corte['triples_str'],
                corte['total_extras_str'],
                corte['excedentes_str'],
            ]
            filas_sheet2.append(('corte', fila_corte))

        for d_aus in dias_ausencia_sin_checada:
            aus_tipo = aus_dias_emp[d_aus]
            aus_label = _ESTADOS_REPORTE_LABELS.get(aus_tipo, aus_tipo.title())
            prefijo_aus = prefijo[:-1] + [aus_label]
            d_aus_str = d_aus.strftime("%d/%m/%Y")
            base_aus_cols = [
                "--", "--", "--",
                d_aus_str,
                aus_label,
                "--", "--", "--", "--", "--",
                d_aus_str,
                aus_label,
                "--",
                turno_nombre,
            ]
            filas_sheet2.append(('ausencia', prefijo_aus + base_aus_cols + [
                dia_ini_nom,
                "0h 00m", "0h 00m", "0h 00m", "0h 00m", "0h 00m", "0h 00m",
            ]))

    # --- ESCRIBIR FILAS HOJA 1 ---
    wrap_cols1 = {idx for idx, h in enumerate(_ASISTENCIA_EXCEL_HEADERS_ASISTENCIAS, start=1) if h in ("IP Registrada", "Nombre del Trabajador")}
    left_cols1 = {idx for idx, h in enumerate(_ASISTENCIA_EXCEL_HEADERS_ASISTENCIAS, start=1) if h in ("Nombre del Trabajador", "Puesto", "Departamento")}
    if filas_sheet1:
        for r_idx, (is_ausencia, vals) in enumerate(filas_sheet1, start=header_row + 1):
            for c_idx, val in enumerate(vals, start=1):
                c = ws1.cell(row=r_idx, column=c_idx, value=val)
                c.border = thin_border
                if is_ausencia and c_idx >= 8:
                    c.fill = fill_ausencia_gris
                    c.font = font_ausencia_gris
                else:
                    c.font = font_cell
                c.alignment = Alignment(
                    horizontal="left" if c_idx in left_cols1 else "center",
                    vertical="center",
                    wrap_text=(c_idx in wrap_cols1),
                )
    elif empty_message:
        ws1.merge_cells(start_row=header_row + 1, start_column=1, end_row=header_row + 1, end_column=len(_ASISTENCIA_EXCEL_HEADERS_ASISTENCIAS))
        c = ws1.cell(row=header_row + 1, column=1, value=empty_message)
        c.alignment = Alignment(horizontal="center", vertical="center")
        c.font = Font(italic=True, color="64748B")

    # --- ESCRIBIR FILAS HOJA 2 ---
    wrap_cols2 = {idx for idx, h in enumerate(_ASISTENCIA_EXCEL_HEADERS_HORAS_EXTRAS, start=1) if h in ("IP Registrada", "Nombre del Trabajador")}
    left_cols2 = {idx for idx, h in enumerate(_ASISTENCIA_EXCEL_HEADERS_HORAS_EXTRAS, start=1) if h in ("Nombre del Trabajador", "Puesto", "Departamento")}
    if filas_sheet2:
        for r_idx, (row_kind, vals) in enumerate(filas_sheet2, start=header_row + 1):
            for c_idx, val in enumerate(vals, start=1):
                c = ws2.cell(row=r_idx, column=c_idx, value=val)
                c.border = thin_border
                if row_kind == 'corte':
                    c.fill = fill_corte
                    c.font = font_corte
                elif row_kind == 'ausencia' and c_idx >= 8:
                    c.fill = fill_ausencia_gris
                    c.font = font_ausencia_gris
                else:
                    c.font = font_cell
                c.alignment = Alignment(
                    horizontal="left" if c_idx in left_cols2 else "center",
                    vertical="center",
                    wrap_text=(c_idx in wrap_cols2),
                )
    elif empty_message:
        ws2.merge_cells(start_row=header_row + 1, start_column=1, end_row=header_row + 1, end_column=len(_ASISTENCIA_EXCEL_HEADERS_HORAS_EXTRAS))
        c = ws2.cell(row=header_row + 1, column=1, value=empty_message)
        c.alignment = Alignment(horizontal="center", vertical="center")
        c.font = Font(italic=True, color="64748B")

    # --- AJUSTAR ANCHOS DE COLUMNAS HOJA 1 ---
    for col_idx, header_name in enumerate(_ASISTENCIA_EXCEL_HEADERS_ASISTENCIAS, start=1):
        col_letter = get_column_letter(col_idx)
        if header_name == "Dispositivo":
            max_len = max((len(str(r[1][col_idx - 1] or '')) for r in filas_sheet1), default=len(header_name))
            ws1.column_dimensions[col_letter].width = max(35, min(80, max_len + 4))
        elif header_name == "Nombre del Trabajador":
            ws1.column_dimensions[col_letter].width = 30
        elif header_name in ("CURP", "RFC"):
            ws1.column_dimensions[col_letter].width = 20
        elif header_name in ("Puesto", "Departamento", "Tipo de Turno"):
            ws1.column_dimensions[col_letter].width = 22
        elif "Ubicación" in header_name or header_name == "IP Registrada":
            ws1.column_dimensions[col_letter].width = 24
        elif header_name in ("Fecha de Entrada", "Fecha de Salida", "Entrada Laboral", "Salida Laboral", "Salida a Comer", "Regreso de Comer"):
            ws1.column_dimensions[col_letter].width = 18
        elif header_name in ("Tiempo Comida", "Horas Brutas", "Horas Netas"):
            ws1.column_dimensions[col_letter].width = 16
        else:
            ws1.column_dimensions[col_letter].width = max(16, len(header_name) + 3)

    # --- AJUSTAR ANCHOS DE COLUMNAS HOJA 2 ---
    for col_idx, header_name in enumerate(_ASISTENCIA_EXCEL_HEADERS_HORAS_EXTRAS, start=1):
        col_letter = get_column_letter(col_idx)
        if header_name == "Dispositivo":
            max_len = max((len(str(r[1][col_idx - 1] or '')) for r in filas_sheet2), default=len(header_name))
            ws2.column_dimensions[col_letter].width = max(35, min(80, max_len + 4))
        elif header_name == "Nombre del Trabajador":
            ws2.column_dimensions[col_letter].width = 38
        elif header_name in ("CURP", "RFC"):
            ws2.column_dimensions[col_letter].width = 20
        elif header_name in ("Puesto", "Departamento", "Tipo de Turno", "Inicio de Semana"):
            ws2.column_dimensions[col_letter].width = 22
        elif "Ubicación" in header_name or header_name == "IP Registrada":
            ws2.column_dimensions[col_letter].width = 24
        elif header_name in ("Fecha de Entrada", "Fecha de Salida", "Entrada Laboral", "Salida Laboral", "Salida a Comer", "Regreso de Comer"):
            ws2.column_dimensions[col_letter].width = 18
        elif header_name in ("Horas Ordinarias", "Horas Extras al Día", "Horas Dobles", "Horas Triples", "Total Extras", "Horas Excedentes"):
            ws2.column_dimensions[col_letter].width = 20
        else:
            ws2.column_dimensions[col_letter].width = max(16, len(header_name) + 3)

    resp = HttpResponse(content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    resp['Content-Disposition'] = f'attachment; filename="{filename}"'
    wb.save(resp)
    return resp



def _exportar_asistencias_excel(empleado, resumen_dias, fecha_inicio, fecha_fin, total_horas_str, config_jornada=None):
    nombre_emp = f"{empleado.nombre} {empleado.apellido_paterno} {empleado.apellido_materno}".strip()
    estado_emp = (getattr(empleado, 'estado', '') or '').strip().lower()
    incluido = estado_emp in _ESTADOS_REPORTE_PERMITIDOS
    total_mostrar = total_horas_str if incluido else "0h 00m"
    estado_txt = _ESTADOS_REPORTE_LABELS.get(estado_emp, empleado.get_estado_display())
    titulo = f"Control de Asistencias - {nombre_emp}"
    subtitulo = (
        f"No. Empleado: {empleado.num_empleado or 'S/N'} | Estado: {estado_txt} | Puesto: {empleado.puesto or '--'} | "
        f"Depto: {empleado.departamento or '--'} | Periodo: {fecha_inicio:%d/%m/%Y} al {fecha_fin:%d/%m/%Y} | "
        f"Total Laborado: {total_mostrar}"
    )
    filename = f"Asistencias_{empleado.num_empleado or empleado.id}_{fecha_inicio:%Y%m%d}_{fecha_fin:%Y%m%d}.xlsx"
    if not config_jornada:
        config_jornada = ConfiguracionJornadaLaboral.para_empresa(empleado.empresa)
    empty_msg = (
        "No se encontraron registros de asistencia para este empleado en el periodo seleccionado."
        if incluido
        else f"No se generan registros en el reporte porque el empleado tiene estado '{estado_txt}'."
    )
    return _render_libro_completo_asistencias(
        titulo,
        subtitulo,
        [(empleado, resumen_dias)] if incluido else [],
        config_jornada,
        filename,
        empty_message=empty_msg,
        fecha_inicio=fecha_inicio,
        fecha_fin=fecha_fin,
    )


def _exportar_asistencias_contratista_workbook(
    titulo,
    subtitulo,
    filename,
    empleados_con_dias,
    config_jornada=None,
    fecha_inicio=None,
    fecha_fin=None,
):
    return _render_libro_completo_asistencias(
        titulo,
        subtitulo,
        empleados_con_dias,
        config_jornada,
        filename,
        empty_message="No se encontraron registros de asistencia para los trabajadores en el periodo seleccionado.",
        fecha_inicio=fecha_inicio,
        fecha_fin=fecha_fin,
    )


@login_required(login_url='/login/')
@_require_any_hr_permission([('empleados', 'exportar_excel_asistencias'), ('asistencias', 'exportador_asistencias')])
def exportar_asistencias_contratista_excel(request):
    """Exporta a Excel las asistencias por contratista, por empleado o de toda la empresa."""
    empresa_actual = get_empresa_actual(request)
    contratista_id = (request.GET.get('contratista_id') or '').strip()
    empleado_id = (request.GET.get('empleado_id') or '').strip()
    fecha_inicio, fecha_fin = _parsear_rango_fechas(request)

    contratista = None
    empleado_unico = None

    if empleado_id:
        emp_obj = (
            Empleado.objects.filter(empresa=empresa_actual, id=empleado_id)
            .select_related('tipo_turno', 'contratista')
            .first()
        )
        if not emp_obj:
            messages.error(request, 'No se encontró el empleado seleccionado.')
            return redirect('lista_empleados')
        empleado_unico = emp_obj
        empleados = [emp_obj] if emp_obj.estado in _ESTADOS_REPORTE_PERMITIDOS else []
    elif contratista_id and contratista_id != 'todos':
        contratista = get_object_or_404(Contratista, id=contratista_id, empresa=empresa_actual)
        empleados = list(
            Empleado.objects.filter(
                empresa=empresa_actual,
                contratista=contratista,
                estado__in=_ESTADOS_REPORTE_PERMITIDOS,
            )
            .select_related('tipo_turno', 'contratista')
            .order_by('apellido_paterno', 'apellido_materno', 'nombre')
        )
    else:
        # Toda la empresa (solo estados que generan reporte: activo, vacaciones, incapacidades)
        empleados = list(
            Empleado.objects.filter(
                empresa=empresa_actual,
                estado__in=_ESTADOS_REPORTE_PERMITIDOS,
            )
            .select_related('tipo_turno', 'contratista')
            .order_by('apellido_paterno', 'apellido_materno', 'nombre')
        )

    registros_qs = AsistenciaEmpleado.objects.filter(
        empresa=empresa_actual,
        empleado__in=empleados,
        fecha__gte=fecha_inicio,
        fecha__lte=fecha_fin,
    ).order_by('empleado_id', 'fecha', 'fecha_hora')

    regs_por_empleado = defaultdict(list)
    for reg in registros_qs:
        regs_por_empleado[reg.empleado_id].append(reg)

    config_jornada = ConfiguracionJornadaLaboral.para_empresa(empresa_actual)
    empleados_con_dias = []
    total_segundos_global = 0
    for emp in empleados:
        turno_emp = _resolver_tipo_turno_empleado(emp, empresa_actual)
        resumen_dias, total_seg_emp = _agrupar_asistencias_por_dia(regs_por_empleado.get(emp.id, []))
        _aplicar_calculo_jornada_dias(resumen_dias, config_jornada, tipo_turno=turno_emp)
        total_segundos_global += total_seg_emp
        empleados_con_dias.append((emp, resumen_dias))

    total_horas_str = _formatear_duracion(timedelta(seconds=total_segundos_global))

    if empleado_unico:
        nombre_emp = f"{empleado_unico.nombre} {empleado_unico.apellido_paterno} {empleado_unico.apellido_materno}".strip()
        titulo = f"Reporte de Asistencias - {nombre_emp}"
        subtitulo = (
            f"No. Empleado: {empleado_unico.num_empleado or 'S/N'} | Puesto: {empleado_unico.puesto or '--'} | "
            f"Depto: {empleado_unico.departamento or '--'} | Periodo: {fecha_inicio:%d/%m/%Y} al {fecha_fin:%d/%m/%Y} | "
            f"Total Laborado: {total_horas_str}"
        )
        filename = f"Asistencias_Empleado_{empleado_unico.num_empleado or empleado_unico.id}_{fecha_inicio:%Y%m%d}_{fecha_fin:%Y%m%d}.xlsx"
    elif contratista:
        titulo = f"Reporte de Asistencias por Contratista - {contratista.nombre_razon_social}"
        subtitulo = (
            f"RFC: {contratista.rfc or 'S/N'} | Trabajadores asignados: {len(empleados_con_dias)} | "
            f"Periodo: {fecha_inicio:%d/%m/%Y} al {fecha_fin:%d/%m/%Y} | Total Laborado: {total_horas_str}"
        )
        filename = f"Asistencias_Contratista_{contratista.id}_{fecha_inicio:%Y%m%d}_{fecha_fin:%Y%m%d}.xlsx"
    else:
        titulo = f"Reporte General de Asistencias - {empresa_actual.nombre}"
        subtitulo = (
            f"Empresa: {empresa_actual.nombre} | Total Trabajadores: {len(empleados_con_dias)} | "
            f"Periodo: {fecha_inicio:%d/%m/%Y} al {fecha_fin:%d/%m/%Y} | Total Laborado: {total_horas_str}"
        )
        filename = f"Asistencias_Empresa_{empresa_actual.id}_{fecha_inicio:%Y%m%d}_{fecha_fin:%Y%m%d}.xlsx"

    return _exportar_asistencias_contratista_workbook(
        titulo,
        subtitulo,
        filename,
        empleados_con_dias,
        config_jornada=config_jornada,
        fecha_inicio=fecha_inicio,
        fecha_fin=fecha_fin,
    )


@login_required(login_url='/login/')
@require_POST
@_require_any_hr_permission([('empleados', 'eliminar_asistencia'), ('asistencias', 'eliminar')], json_response=True)
def eliminar_asistencia_dia_ajax(request, id):
    """Elimina los registros de asistencia de un día específico para que el empleado pueda volver a checar."""
    empresa_actual = get_empresa_actual(request)
    empleado = get_object_or_404(Empleado, id=id, empresa=empresa_actual)

    fecha_str = (request.POST.get('fecha') or '').strip()
    try:
        fecha_obj = datetime.strptime(fecha_str, '%Y-%m-%d').date()
    except ValueError:
        return JsonResponse({'success': False, 'error': 'Fecha inválida.'}, status=400)

    # Buscamos la jornada con _agrupar_asistencias_por_dia por si abarca registros del día siguiente (turno nocturno)
    registros_qs = AsistenciaEmpleado.objects.filter(
        empresa=empresa_actual,
        empleado=empleado,
        fecha__in=[fecha_obj, fecha_obj + timedelta(days=1)]
    ).order_by('fecha', 'fecha_hora')

    dias, _ = _agrupar_asistencias_por_dia(registros_qs)
    dia = next((d for d in dias if d['fecha'] == fecha_obj), None)

    if not dia or not dia.get('todos'):
        registros_directos = AsistenciaEmpleado.objects.filter(
            empresa=empresa_actual,
            empleado=empleado,
            fecha=fecha_obj
        )
        if not registros_directos.exists():
            return JsonResponse({'success': False, 'error': 'No se encontraron registros para la fecha indicada.'}, status=404)
        registros_a_eliminar = list(registros_directos)
    else:
        registros_a_eliminar = dia['todos']

    eliminados = len(registros_a_eliminar)
    for reg in registros_a_eliminar:
        if reg.foto:
            try:
                reg.foto.delete(save=False)
            except Exception:
                pass
        reg.delete()

    return JsonResponse({
        'success': True,
        'message': f'Se eliminaron {eliminados} registro(s) de la jornada del {fecha_obj.strftime("%d/%m/%Y")}. El empleado ya puede volver a registrar su asistencia.'
    })


@login_required(login_url='/login/')
@require_POST
@require_hr_permission('empleados', 'editar_asistencias', json_response=True)
def desvincular_dispositivo_empleado_ajax(request, id):
    """Desvincula el token de teléfono autorizado del empleado para permitirle vincular uno nuevo."""
    empresa_actual = get_empresa_actual(request)
    empleado = get_object_or_404(Empleado, id=id, empresa=empresa_actual)

    if not empleado.dispositivo_token:
        return JsonResponse({'success': False, 'error': 'Este empleado no tiene ningún teléfono vinculado actualmente.'}, status=400)

    empleado.dispositivo_token = None
    empleado.dispositivo_nombre = None
    empleado.dispositivo_vinculado_en = None
    empleado.save(update_fields=['dispositivo_token', 'dispositivo_nombre', 'dispositivo_vinculado_en'])

    return JsonResponse({
        'success': True,
        'message': 'Teléfono desvinculado correctamente. El próximo registro de asistencia vinculará el nuevo equipo.'
    })


@login_required(login_url='/login/')
@require_POST
@require_hr_permission('empleados', 'editar_asistencias', json_response=True)
def restablecer_rostro_empleado_ajax(request, id):
    """Elimina la foto de referencia y firma facial del empleado para permitirle enrolar su rostro nuevamente."""
    empresa_actual = get_empresa_actual(request)
    empleado = get_object_or_404(Empleado, id=id, empresa=empresa_actual)

    if not empleado.descriptor_facial and not empleado.foto_referencia:
        return JsonResponse({
            'success': False,
            'error': 'Este empleado aún no tiene un perfil facial registrado.'
        }, status=400)

    if empleado.foto_referencia:
        try:
            empleado.foto_referencia.delete(save=False)
        except Exception:
            pass

    empleado.foto_referencia = None
    empleado.descriptor_facial = None
    empleado.rostro_registrado_en = None
    empleado.consentimiento_biometrico_aceptado = False
    empleado.save(update_fields=[
        'foto_referencia',
        'descriptor_facial',
        'rostro_registrado_en',
        'consentimiento_biometrico_aceptado',
    ])

    return JsonResponse({
        'success': True,
        'message': 'Perfil facial restablecido correctamente. El empleado deberá registrar su rostro en su próxima entrada o salida laboral.'
    })


_TIPOS_ORDEN = ('entrada_laboral', 'salida_comer', 'regreso_comer', 'salida_laboral')
_TIPOS_LABELS = {
    'entrada_laboral': 'Entrada Laboral',
    'salida_comer': 'Salida a Comer',
    'regreso_comer': 'Entrada a Comer',
    'salida_laboral': 'Salida Laboral',
}


def _capturar_snapshot_dia(empresa, empleado, fecha_obj):
    """Captura el estado actual de una jornada en formato JSON comparable (original / actual)."""
    registros = AsistenciaEmpleado.objects.filter(
        empresa=empresa,
        empleado=empleado,
        fecha__in=[fecha_obj, fecha_obj + timedelta(days=1)]
    ).order_by('fecha', 'fecha_hora')
    dias, _ = _agrupar_asistencias_por_dia(registros)
    dia = next((d for d in dias if d['fecha'] == fecha_obj), None)

    movimientos = {}
    notas = ''
    for tipo in _TIPOS_ORDEN:
        reg = dia.get(tipo) if dia else None
        if reg:
            if not notas and reg.notas:
                notas = reg.notas
            loc_dt = timezone.localtime(reg.fecha_hora)
            movimientos[tipo] = {
                'fecha': loc_dt.strftime('%Y-%m-%d'),
                'hora': loc_dt.strftime('%H:%M:%S'),
                'latitud': str(reg.latitud) if reg.latitud is not None else '',
                'longitud': str(reg.longitud) if reg.longitud is not None else '',
            }
        else:
            movimientos[tipo] = None

    return {
        'fecha': fecha_obj.strftime('%Y-%m-%d'),
        'notas': notas,
        'movimientos': movimientos,
    }


def _formatear_mov_snapshot(mov, fecha_jornada_str):
    if not mov or not mov.get('hora'):
        return 'Sin registro'
    hora = mov.get('hora', '')
    f_mov = mov.get('fecha', '')
    if f_mov and fecha_jornada_str and f_mov != fecha_jornada_str:
        try:
            f_txt = datetime.strptime(f_mov, '%Y-%m-%d').strftime('%d/%m/%Y')
            return f"{f_txt} {hora}"
        except ValueError:
            return f"{f_mov} {hora}"
    return hora


def _construir_resumen_cambios(snap_orig, snap_prop):
    """Genera la lista legible de diferencias entre el estado original y el propuesto/actual."""
    cambios = []
    f_orig = (snap_orig or {}).get('fecha', '')
    f_prop = (snap_prop or {}).get('fecha', '')

    if f_orig != f_prop:
        def _fmt_f(f_str):
            try:
                return datetime.strptime(f_str, '%Y-%m-%d').strftime('%d/%m/%Y')
            except Exception:
                return f_str or '--'
        cambios.append({
            'campo': 'Fecha de Jornada',
            'antes': _fmt_f(f_orig),
            'despues': _fmt_f(f_prop),
            'tipo': 'modificado',
        })

    movs_orig = (snap_orig or {}).get('movimientos') or {}
    movs_prop = (snap_prop or {}).get('movimientos') or {}

    for tipo in _TIPOS_ORDEN:
        m_o = movs_orig.get(tipo)
        m_p = movs_prop.get(tipo)
        label = _TIPOS_LABELS.get(tipo, tipo)

        if m_o is None and m_p is None:
            continue

        if m_o is None and m_p is not None:
            cambios.append({
                'campo': label,
                'antes': 'Sin registro',
                'despues': _formatear_mov_snapshot(m_p, f_prop),
                'tipo': 'agregado',
            })
            continue

        if m_o is not None and m_p is None:
            cambios.append({
                'campo': label,
                'antes': _formatear_mov_snapshot(m_o, f_orig),
                'despues': 'Eliminado',
                'tipo': 'eliminado',
            })
            continue

        hora_o = (m_o.get('hora') or '')[:8]
        hora_p = (m_p.get('hora') or '')[:8]
        fecha_o = m_o.get('fecha') or f_orig
        fecha_p = m_p.get('fecha') or f_prop
        lat_o = (m_o.get('latitud') or '').strip()
        lng_o = (m_o.get('longitud') or '').strip()
        lat_p = (m_p.get('latitud') or '').strip()
        lng_p = (m_p.get('longitud') or '').strip()

        cambio_hora = (hora_o != hora_p) or (fecha_o != fecha_p)
        cambio_gps = (lat_o != lat_p) or (lng_o != lng_p)

        if cambio_hora or cambio_gps:
            antes_txt = _formatear_mov_snapshot(m_o, f_orig)
            despues_txt = _formatear_mov_snapshot(m_p, f_prop)
            if cambio_gps and not cambio_hora:
                antes_txt += f" (GPS: {lat_o or '--'}, {lng_o or '--'})"
                despues_txt += f" (GPS: {lat_p or '--'}, {lng_p or '--'})"
            cambios.append({
                'campo': label,
                'antes': antes_txt,
                'despues': despues_txt,
                'tipo': 'modificado',
            })

    notas_o = ((snap_orig or {}).get('notas') or '').strip()
    notas_p = ((snap_prop or {}).get('notas') or '').strip()
    if notas_o != notas_p and not cambios:
        cambios.append({
            'campo': 'Notas / Observaciones',
            'antes': notas_o or 'Sin notas',
            'despues': notas_p or 'Sin notas',
            'tipo': 'modificado',
        })

    return cambios


def _validar_firma_canvas_base64(firma_b64, filename_prefix):
    """Valida que la firma en base64 sea una imagen válida con trazos visibles (no en blanco)."""
    if not firma_b64 or ';base64,' not in firma_b64:
        return None, 'Debes colocar tu firma en el recuadro para aceptar el cambio.'
    try:
        header, b64_data = firma_b64.split(';base64,', 1)
        raw_bytes = base64.b64decode(b64_data)
        if len(raw_bytes) < 200 or len(raw_bytes) > 2 * 1024 * 1024:
            return None, 'La firma capturada no es válida. Vuelve a firmar.'
        img = Image.open(BytesIO(raw_bytes)).convert('RGBA')
        alpha = img.getchannel('A')
        bbox = alpha.getbbox()
        if not bbox:
            return None, 'El recuadro de firma está vacío. Por favor dibuja tu firma.'
        hist = alpha.histogram()
        non_empty_px = sum(hist[25:])
        if non_empty_px < 40:
            return None, 'Tu firma es demasiado pequeña o está vacía. Dibuja tu firma completa.'

        max_w = 600
        if img.width > max_w:
            ratio = max_w / float(img.width)
            resample = getattr(Image, 'Resampling', Image).LANCZOS
            img = img.resize((max_w, max(1, int(img.height * ratio))), resample)

        fondo = Image.new('RGB', img.size, (255, 255, 255))
        fondo.paste(img, mask=img.split()[3])
        buf = BytesIO()
        fondo.save(buf, format='PNG', optimize=True)
        return ContentFile(buf.getvalue(), name=f"{filename_prefix}_{uuid.uuid4().hex[:8]}.png"), None
    except Exception:
        return None, 'No se pudo procesar la imagen de tu firma. Intenta firmar nuevamente.'


def _aplicar_cambio_asistencia_desde_solicitud(solicitud):
    """Aplica los datos propuestos de una solicitud aprobada sobre AsistenciaEmpleado."""
    empresa = solicitud.empresa
    empleado = solicitud.empleado
    fecha_original = solicitud.fecha_original
    fecha_destino = solicitud.fecha_destino
    prop = solicitud.datos_propuestos or {}
    movs_prop = prop.get('movimientos') or {}
    notas = (solicitud.notas_observaciones or prop.get('notas') or '').strip()
    tz_actual = timezone.get_current_timezone()

    registros_orig_qs = AsistenciaEmpleado.objects.filter(
        empresa=empresa,
        empleado=empleado,
        fecha__in=[fecha_original, fecha_original + timedelta(days=1)]
    ).order_by('fecha', 'fecha_hora')
    dias, _ = _agrupar_asistencias_por_dia(registros_orig_qs)
    dia_orig = next((d for d in dias if d['fecha'] == fecha_original), {})

    entrada_prop = movs_prop.get('entrada_laboral')
    entrada_hora_obj = _parsear_hora(entrada_prop['hora']) if (entrada_prop and entrada_prop.get('hora')) else None

    for tipo in _TIPOS_ORDEN:
        datos_mov = movs_prop.get(tipo)
        reg_existente = dia_orig.get(tipo)

        if not datos_mov or not datos_mov.get('hora'):
            if reg_existente:
                if reg_existente.foto:
                    try:
                        reg_existente.foto.delete(save=False)
                    except Exception:
                        pass
                reg_existente.delete()
            AsistenciaEmpleado.objects.filter(
                empresa=empresa,
                empleado=empleado,
                fecha=fecha_original,
                tipo=tipo
            ).delete()
            continue

        hora_obj = _parsear_hora(datos_mov['hora'])
        if not hora_obj:
            continue

        fecha_mov_str = (datos_mov.get('fecha') or '').strip()
        fecha_dt_real = fecha_destino
        if fecha_mov_str:
            try:
                fecha_dt_real = datetime.strptime(fecha_mov_str, '%Y-%m-%d').date()
            except ValueError:
                fecha_dt_real = fecha_destino
        elif tipo != 'entrada_laboral' and entrada_hora_obj and hora_obj < entrada_hora_obj:
            fecha_dt_real = fecha_destino + timedelta(days=1)

        lat, lng, _ = _parsear_coordenadas(datos_mov.get('latitud'), datos_mov.get('longitud'))
        aware_dt = timezone.make_aware(datetime.combine(fecha_dt_real, hora_obj), tz_actual)

        if reg_existente:
            reg = reg_existente
            reg.fecha = fecha_destino
            reg.fecha_hora = aware_dt
            reg.latitud = lat
            reg.longitud = lng
            reg.notas = notas
        else:
            reg = AsistenciaEmpleado(
                empresa=empresa,
                empleado=empleado,
                sucursal=empleado.sucursal,
                tipo=tipo,
                fecha=fecha_destino,
                fecha_hora=aware_dt,
                latitud=lat,
                longitud=lng,
                notas=notas,
            )
        reg.save()

        if reg_existente:
            AsistenciaEmpleado.objects.filter(
                empresa=empresa,
                empleado=empleado,
                fecha=fecha_original,
                tipo=tipo
            ).exclude(id=reg.id).delete()

    return _capturar_snapshot_dia(empresa, empleado, fecha_destino)


def _parsear_hora(hora_str):
    for fmt in ('%H:%M:%S', '%H:%M'):
        try:
            return datetime.strptime(hora_str, fmt).time()
        except ValueError:
            continue
    return None


def _parsear_coordenadas(lat_raw, lng_raw):
    lat_str = (lat_raw or '').strip()
    lng_str = (lng_raw or '').strip()
    if not lat_str and not lng_str:
        return None, None, None
    if not lat_str or not lng_str:
        return None, None, 'Debes indicar tanto latitud como longitud (o dejar ambas vacías).'
    try:
        lat = Decimal(lat_str).quantize(Decimal('0.0000001'))
        lng = Decimal(lng_str).quantize(Decimal('0.0000001'))
        if not (-90 <= lat <= 90) or not (-180 <= lng <= 180):
            return None, None, 'Coordenadas GPS fuera de rango válido.'
        return lat, lng, None
    except (InvalidOperation, ValueError):
        return None, None, 'Formato inválido en coordenadas GPS.'


@login_required(login_url='/login/')
@_require_any_hr_permission([('empleados', 'editar_asistencias'), ('asistencias', 'editar')], json_response=True)
def obtener_asistencia_dia_json(request, id):
    """Devuelve los registros editables de asistencia de un empleado para una fecha."""
    empresa_actual = get_empresa_actual(request)
    empleado = get_object_or_404(Empleado, id=id, empresa=empresa_actual)

    fecha_str = (request.GET.get('fecha') or '').strip()
    try:
        fecha_obj = datetime.strptime(fecha_str, '%Y-%m-%d').date()
    except ValueError:
        return JsonResponse({'success': False, 'error': 'Fecha inválida.'}, status=400)

    # Buscamos registros de la fecha indicada y del día siguiente para capturar turnos nocturnos
    registros = AsistenciaEmpleado.objects.filter(
        empresa=empresa_actual,
        empleado=empleado,
        fecha__in=[fecha_obj, fecha_obj + timedelta(days=1)]
    ).order_by('fecha', 'fecha_hora')

    dias, _ = _agrupar_asistencias_por_dia(registros)
    dia = next((d for d in dias if d['fecha'] == fecha_obj), None)
    if not dia and dias:
        dia = dias[0]

    movimientos = {}
    notas = ''
    for tipo in _TIPOS_ORDEN:
        reg = dia.get(tipo) if dia else None
        if reg:
            if not notas and reg.notas:
                notas = reg.notas
            loc_dt = timezone.localtime(reg.fecha_hora)
            es_dia_sig = loc_dt.date() > fecha_obj
            movimientos[tipo] = {
                'fecha': loc_dt.strftime('%Y-%m-%d'),
                'hora': loc_dt.strftime('%H:%M:%S'),
                'es_dia_siguiente': es_dia_sig,
                'latitud': str(reg.latitud) if reg.latitud is not None else '',
                'longitud': str(reg.longitud) if reg.longitud is not None else '',
                'foto_url': '',
            }
        else:
            movimientos[tipo] = {
                'fecha': fecha_obj.strftime('%Y-%m-%d'),
                'hora': '',
                'es_dia_siguiente': False,
                'latitud': '',
                'longitud': '',
                'foto_url': '',
            }

    return JsonResponse({
        'success': True,
        'data': {
            'fecha': fecha_obj.strftime('%Y-%m-%d'),
            'es_turno_nocturno': dia.get('es_turno_nocturno', False) if dia else False,
            'notas': notas,
            'movimientos': movimientos,
        }
    })


@login_required(login_url='/login/')
@require_POST
@_require_any_hr_permission([('empleados', 'editar_asistencias'), ('asistencias', 'editar')], json_response=True)
def editar_asistencia_dia_ajax(request, id):
    """
    Crea una solicitud de cambio de asistencia pendiente de aprobación por el colaborador.
    Los cambios NO se aplican hasta que el colaborador firme con su rostro y firma autógrafa
    desde su módulo Comunicados en el mismo dispositivo vinculado.
    """
    empresa_actual = get_empresa_actual(request)
    empleado = get_object_or_404(Empleado, id=id, empresa=empresa_actual)

    fecha_orig_str = (request.POST.get('fecha_original') or '').strip()
    fecha_dest_str = (request.POST.get('fecha') or fecha_orig_str).strip()
    try:
        fecha_original = datetime.strptime(fecha_orig_str, '%Y-%m-%d').date()
        fecha_destino = datetime.strptime(fecha_dest_str, '%Y-%m-%d').date()
    except ValueError:
        return JsonResponse({'success': False, 'error': 'La fecha indicada no es válida.'}, status=400)

    if fecha_destino != fecha_original and AsistenciaEmpleado.objects.filter(
        empresa=empresa_actual, empleado=empleado, fecha=fecha_destino
    ).exists():
        return JsonResponse({
            'success': False,
            'error': f'Ya existen registros de asistencia en la fecha {fecha_destino.strftime("%d/%m/%Y")}.'
        }, status=400)

    notas = (request.POST.get('notas') or '').strip()

    al_menos_uno = False
    movs_propuestos = {}
    parsed_horas = {}
    for tipo in _TIPOS_ORDEN:
        hora_raw = (request.POST.get(f'{tipo}_hora') or '').strip()
        fecha_raw = (request.POST.get(f'{tipo}_fecha') or '').strip()
        if not hora_raw:
            movs_propuestos[tipo] = None
            continue

        al_menos_uno = True
        hora_obj = _parsear_hora(hora_raw)
        if not hora_obj:
            return JsonResponse({'success': False, 'error': f'Hora inválida en {tipo.replace("_", " ")}.'}, status=400)
        parsed_horas[tipo] = hora_obj

        fecha_mov = None
        if fecha_raw:
            try:
                fecha_mov = datetime.strptime(fecha_raw, '%Y-%m-%d').date()
            except ValueError:
                return JsonResponse({'success': False, 'error': f'Fecha inválida en {tipo.replace("_", " ")}.'}, status=400)

        lat, lng, gps_err = _parsear_coordenadas(
            request.POST.get(f'{tipo}_latitud'),
            request.POST.get(f'{tipo}_longitud'),
        )
        if gps_err:
            return JsonResponse({'success': False, 'error': gps_err}, status=400)

        movs_propuestos[tipo] = {
            'fecha': fecha_mov.strftime('%Y-%m-%d') if fecha_mov else '',
            'hora': hora_obj.strftime('%H:%M:%S'),
            'latitud': str(lat) if lat is not None else '',
            'longitud': str(lng) if lng is not None else '',
        }

    if not al_menos_uno:
        return JsonResponse({
            'success': False,
            'error': 'Captura al menos un horario (para borrar el día completo usa el botón Eliminar).'
        }, status=400)

    entrada_hora = parsed_horas.get('entrada_laboral')
    for tipo in _TIPOS_ORDEN:
        m = movs_propuestos.get(tipo)
        if m and not m['fecha']:
            f_real = fecha_destino
            if tipo != 'entrada_laboral' and entrada_hora and parsed_horas.get(tipo) and parsed_horas[tipo] < entrada_hora:
                f_real = fecha_destino + timedelta(days=1)
            m['fecha'] = f_real.strftime('%Y-%m-%d')

    snapshot_original = _capturar_snapshot_dia(empresa_actual, empleado, fecha_original)
    snapshot_propuesto = {
        'fecha': fecha_destino.strftime('%Y-%m-%d'),
        'notas': notas,
        'movimientos': movs_propuestos,
    }
    resumen_cambios = _construir_resumen_cambios(snapshot_original, snapshot_propuesto)

    if not resumen_cambios:
        return JsonResponse({
            'success': False,
            'error': 'No se detectaron cambios respecto a la asistencia actual.'
        }, status=400)

    solicitante_nombre = (request.user.get_full_name() or '').strip() or request.user.username

    solicitud = SolicitudCambioAsistencia.objects.create(
        empresa=empresa_actual,
        empleado=empleado,
        fecha_original=fecha_original,
        fecha_destino=fecha_destino,
        estado='pendiente',
        solicitado_por=request.user,
        solicitante_nombre=solicitante_nombre,
        notas_observaciones=notas,
        datos_originales=snapshot_original,
        datos_propuestos=snapshot_propuesto,
        resumen_cambios=resumen_cambios,
    )

    nombre_emp = f"{empleado.nombre} {empleado.apellido_paterno}".strip()
    return JsonResponse({
        'success': True,
        'pendiente_aprobacion': True,
        'solicitud_id': solicitud.id,
        'message': (
            f'Solicitud de cambio enviada a {nombre_emp} para la jornada del {fecha_original.strftime("%d/%m/%Y")}. '
            'El cambio se aplicará cuando el colaborador lo apruebe con su rostro y firma en el módulo Comunicados.'
        )
    })


@login_required(login_url='/login/')
@require_POST
@require_hr_permission('empleados', 'editar_asistencias', json_response=True)
def cancelar_solicitud_cambio_ajax(request, id, solicitud_id):
    """Permite al administrador cancelar una solicitud pendiente antes de ser firmada por el colaborador."""
    empresa_actual = get_empresa_actual(request)
    empleado = get_object_or_404(Empleado, id=id, empresa=empresa_actual)
    solicitud = get_object_or_404(
        SolicitudCambioAsistencia,
        id=solicitud_id,
        empresa=empresa_actual,
        empleado=empleado
    )
    if solicitud.estado != 'pendiente':
        return JsonResponse({
            'success': False,
            'error': 'Solo se pueden cancelar solicitudes que aún estén pendientes de aprobación.'
        }, status=400)
    solicitud.delete()
    return JsonResponse({'success': True, 'message': 'Solicitud de cambio pendiente cancelada correctamente.'})


@login_required(login_url='/login/')
def portal_comunicados_empleado(request):
    """Módulo Comunicados en el portal del colaborador para revisar y firmar cambios de asistencia."""
    empleado = getattr(request.user, 'empleado', None)
    if not empleado:
        return redirect('dashboard_inicio')

    empresa = empleado.empresa
    solicitudes_qs = SolicitudCambioAsistencia.objects.filter(
        empresa=empresa,
        empleado=empleado
    ).select_related('solicitado_por').order_by('-fecha_solicitud', '-id')

    pendientes = []
    historial = []
    for sol in solicitudes_qs:
        if sol.estado == 'pendiente':
            pendientes.append(sol)
        else:
            historial.append(sol)

    tiene_rostro_registrado = bool(
        empleado.descriptor_facial
        and isinstance(empleado.descriptor_facial, list)
        and len(empleado.descriptor_facial) == _FACE_DESCRIPTOR_LEN
    )

    solicitudes_ausencia_equipo = list(AusenciaEmpleado.objects.filter(
        empresa=empresa,
        empleado__supervisor_empleado=empleado,
        estado='pendiente_jefe',
    ).select_related('empleado', 'empleado__tipo_turno').order_by('-fecha_creacion', '-id'))
    cfg_com = ConfiguracionJornadaLaboral.objects.filter(empresa=empresa).first()
    vig_com_cache = {}
    for aus_eq in solicitudes_ausencia_equipo:
        aus_eq.dias_efectivos = _contar_dias_ausencia_efectivos(
            empresa, aus_eq.empleado, aus_eq.fecha_inicio, aus_eq.fecha_fin,
            config_jornada=cfg_com, vigencias_cache=vig_com_cache,
        )

    return render(request, 'recursos_humanos/portal_comunicados.html', {
        'empresa': empresa,
        'empleado': empleado,
        'hoy': timezone.localdate(),
        'pendientes': pendientes,
        'historial': historial[:60],
        'tiene_rostro_registrado': tiene_rostro_registrado,
        'tiene_dispositivo_vinculado': bool(empleado.dispositivo_token),
        'tipos_ausencia': AusenciaEmpleado.TIPO_CHOICES,
        'solicitudes_ausencia_equipo': solicitudes_ausencia_equipo,
    })


@login_required(login_url='/login/')
@require_POST
def responder_comunicado_cambio_ajax(request, solicitud_id):
    """
    Endpoint del colaborador para aprobar (con rostro + prueba de vida + firma autógrafa + mismo dispositivo)
    o rechazar una solicitud de cambio de asistencia.
    """
    empleado = getattr(request.user, 'empleado', None)
    if not empleado:
        return JsonResponse({'success': False, 'error': 'Tu usuario no está vinculado a un empleado.'}, status=403)

    if empleado.estado not in ('activo', 'vacaciones', 'incapacidades'):
        return JsonResponse({'success': False, 'error': 'Tu perfil de empleado no se encuentra activo.'}, status=403)

    solicitud = get_object_or_404(
        SolicitudCambioAsistencia,
        id=solicitud_id,
        empresa=empleado.empresa,
        empleado=empleado
    )

    if solicitud.estado != 'pendiente':
        return JsonResponse({
            'success': False,
            'error': 'Esta solicitud ya fue atendida anteriormente.'
        }, status=409)

    accion = (request.POST.get('accion') or 'aprobar').strip().lower()
    if accion not in ('aprobar', 'rechazar'):
        return JsonResponse({'success': False, 'error': 'Acción inválida.'}, status=400)

    ahora = timezone.now()
    user_agent = (request.META.get('HTTP_USER_AGENT') or '')[:255]
    dispositivo_nombre = _resumir_dispositivo(request.POST.get('dispositivo_nombre'), user_agent)
    token_presentado = _leer_token_dispositivo_request(request, empleado)
    ip_actual = _obtener_ip_cliente(request)
    nombre_completo = f"{empleado.nombre} {empleado.apellido_paterno} {empleado.apellido_materno or ''}".strip()
    num_emp = (empleado.num_empleado or '').strip()

    # Validar mismo dispositivo con el que checa
    if empleado.dispositivo_token:
        if token_presentado != empleado.dispositivo_token:
            return JsonResponse({
                'success': False,
                'error': (
                    'Debes responder esta solicitud desde el mismo teléfono vinculado con el que checas tu asistencia. '
                    'Si cambiaste de celular, solicita a Recursos Humanos desvincular tu dispositivo anterior.'
                )
            }, status=403)
        token_final = empleado.dispositivo_token
    else:
        if accion == 'aprobar':
            return JsonResponse({
                'success': False,
                'error': 'Aún no tienes un teléfono vinculado. Registra tu asistencia primero en "Mi Asistencia" desde tu teléfono autorizado.'
            }, status=403)
        token_final = ''

    if accion == 'rechazar':
        motivo = (request.POST.get('motivo_rechazo') or '').strip()[:500]
        solicitud.estado = 'rechazada'
        solicitud.respondido_en = ahora
        solicitud.nombre_colaborador_snapshot = nombre_completo
        solicitud.num_empleado_snapshot = num_emp
        solicitud.dispositivo_token = token_final
        solicitud.dispositivo_nombre = dispositivo_nombre
        solicitud.ip_address = ip_actual
        solicitud.user_agent = user_agent
        solicitud.motivo_rechazo = motivo
        solicitud.save()
        return JsonResponse({
            'success': True,
            'message': 'Has rechazado la solicitud de cambio. Tu asistencia original se mantiene sin modificaciones.'
        })

    # --- FLUJO DE APROBACIÓN BILATERAL ---
    descriptor_guardado = _parsear_descriptor_facial(empleado.descriptor_facial)
    if descriptor_guardado is None:
        return JsonResponse({
            'success': False,
            'error': 'Aún no tienes un rostro registrado. Realiza tu registro facial primero en el módulo "Mi Asistencia".'
        }, status=400)

    liveness_ok = (request.POST.get('liveness_verified') or '').strip().lower() in ('1', 'true', 'si', 'yes')
    if not liveness_ok:
        return JsonResponse({
            'success': False,
            'error': 'Debes completar la verificación facial (prueba de vida) antes de aprobar el cambio.'
        }, status=400)

    descriptor_actual = _parsear_descriptor_facial(request.POST.get('face_descriptor'))
    if descriptor_actual is None:
        return JsonResponse({
            'success': False,
            'error': 'No se pudo analizar tu rostro correctamente. Intenta nuevamente con buena iluminación.'
        }, status=400)

    coincide, distancia, similitud_pct = _comparar_descriptores_faciales(descriptor_actual, descriptor_guardado)
    if not coincide:
        return JsonResponse({
            'success': False,
            'face_mismatch': True,
            'similitud_facial': similitud_pct,
            'error': (
                f'Tu rostro no coincide con el perfil registrado (similitud: {similitud_pct:.0f}%). '
                'No es posible aprobar el cambio hasta confirmar tu identidad.'
            )
        }, status=403)

    firma_file, firma_err = _validar_firma_canvas_base64(
        request.POST.get('firma_base64'),
        f"firma_emp_{empleado.id}_sol_{solicitud.id}"
    )
    if firma_err:
        return JsonResponse({'success': False, 'error': firma_err}, status=400)

    if solicitud.fecha_destino != solicitud.fecha_original and AsistenciaEmpleado.objects.filter(
        empresa=empleado.empresa,
        empleado=empleado,
        fecha=solicitud.fecha_destino
    ).exists():
        return JsonResponse({
            'success': False,
            'error': f'Ya existen registros en la fecha destino {solicitud.fecha_destino.strftime("%d/%m/%Y")}. Contacta a Recursos Humanos.'
        }, status=409)

    try:
        with transaction.atomic():
            sol_locked = SolicitudCambioAsistencia.objects.select_for_update().get(id=solicitud.id)
            if sol_locked.estado != 'pendiente':
                return JsonResponse({'success': False, 'error': 'Esta solicitud ya fue procesada.'}, status=409)

            snapshot_antes = _capturar_snapshot_dia(empleado.empresa, empleado, sol_locked.fecha_original)
            snapshot_despues = _aplicar_cambio_asistencia_desde_solicitud(sol_locked)
            resumen_final = _construir_resumen_cambios(snapshot_antes, snapshot_despues) or sol_locked.resumen_cambios

            hora_local_str = timezone.localtime(ahora).strftime('%d/%m/%Y %H:%M:%S')
            leyenda = (
                f"Yo, {nombre_completo}"
                f"{f' (No. Empleado: {num_emp})' if num_emp else ''}, "
                f"acepto y autorizo la modificación de mi asistencia correspondiente a la jornada del "
                f"{sol_locked.fecha_original.strftime('%d/%m/%Y')}, firmada electrónicamente con verificación facial "
                f"({similitud_pct:.1f}%) y firma autógrafa el {hora_local_str} desde mi dispositivo vinculado."
            )

            sol_locked.estado = 'aprobada'
            sol_locked.datos_originales = snapshot_antes
            sol_locked.datos_actuales = snapshot_despues
            sol_locked.resumen_cambios = resumen_final
            sol_locked.respondido_en = ahora
            sol_locked.nombre_colaborador_snapshot = nombre_completo
            sol_locked.num_empleado_snapshot = num_emp
            sol_locked.firma_colaborador = firma_file
            sol_locked.verificacion_facial_aprobada = True
            sol_locked.similitud_facial = similitud_pct
            sol_locked.prueba_vida_superada = True
            sol_locked.dispositivo_token = token_final
            sol_locked.dispositivo_nombre = dispositivo_nombre
            sol_locked.ip_address = ip_actual
            sol_locked.user_agent = user_agent
            sol_locked.texto_consentimiento = leyenda
            sol_locked.save()
    except Exception as e:
        return JsonResponse({'success': False, 'error': f'Error al aplicar el cambio de asistencia: {str(e)}'}, status=500)

    signed_device_token = _firmar_token_dispositivo(empleado.id, token_final)
    resp = JsonResponse({
        'success': True,
        'signed_device_token': signed_device_token,
        'message': (
            f'Cambio de asistencia aprobado y aplicado correctamente ({similitud_pct:.0f}% coincidencia facial). '
            'Se guardó tu firma y el historial completo del cambio.'
        )
    })
    resp.set_cookie(
        _cookie_dispositivo_name(empleado.id),
        signed_device_token,
        max_age=60 * 60 * 24 * 365 * 5,
        httponly=True,
        samesite='Lax',
        secure=request.is_secure(),
    )
    return resp



@login_required(login_url='/login/')
@require_hr_permission('asistencias', 'ver')
def lista_asistencias_dia(request):
    """Módulo general de Asistencias: muestra las asistencias checadas en el día (por defecto hoy)."""
    from django.core.paginator import Paginator
    from django.db.models import Q
    from preferencias.models import Sucursal

    empresa_actual = get_empresa_actual(request)
    hoy = timezone.localdate()

    fecha_raw = (request.GET.get('fecha') or '').strip()
    if fecha_raw:
        try:
            fecha_consulta = datetime.strptime(fecha_raw, '%Y-%m-%d').date()
        except ValueError:
            fecha_consulta = hoy
    else:
        fecha_consulta = hoy

    q = (request.GET.get('q') or '').strip()
    f_contratista = (request.GET.get('contratista') or '').strip()
    f_sucursal = request.GET.get('sucursal')
    if f_sucursal is None:
        f_sucursal = str(request.session.get('sucursal_id') or '')

    fechas_ventana = [
        fecha_consulta - timedelta(days=1),
        fecha_consulta,
        fecha_consulta + timedelta(days=1),
    ]

    registros_qs = (
        AsistenciaEmpleado.objects.filter(
            empresa=empresa_actual,
            fecha__in=fechas_ventana,
        )
        .select_related('empleado', 'empleado__contratista', 'empleado__sucursal')
        .order_by('empleado_id', 'fecha', 'fecha_hora')
    )

    if q:
        registros_qs = registros_qs.filter(
            Q(empleado__nombre__icontains=q)
            | Q(empleado__apellido_paterno__icontains=q)
            | Q(empleado__apellido_materno__icontains=q)
            | Q(empleado__num_empleado__icontains=q)
            | Q(empleado__nss__icontains=q)
            | Q(empleado__curp__icontains=q)
        )
    if f_contratista:
        registros_qs = registros_qs.filter(empleado__contratista_id=f_contratista)
    if f_sucursal:
        registros_qs = registros_qs.filter(empleado__sucursal_id=f_sucursal)

    regs_por_empleado = defaultdict(list)
    empleados_map = {}
    for reg in registros_qs:
        regs_por_empleado[reg.empleado_id].append(reg)
        empleados_map[reg.empleado_id] = reg.empleado

    filas_dia = []
    for emp_id, regs_emp in regs_por_empleado.items():
        dias_emp, _ = _agrupar_asistencias_por_dia(regs_emp)
        dia_hoy = next((d for d in dias_emp if d['fecha'] == fecha_consulta), None)
        if dia_hoy and dia_hoy.get('todos'):
            ultima_dt = max(r.fecha_hora for r in dia_hoy['todos'])
            filas_dia.append({
                'empleado': empleados_map[emp_id],
                'dia': dia_hoy,
                'ultima_dt': ultima_dt,
            })

    filas_dia.sort(key=lambda item: item['ultima_dt'], reverse=True)

    paginator = Paginator(filas_dia, 25)
    page_obj = paginator.get_page(request.GET.get('page'))

    contratistas = Contratista.objects.filter(empresa=empresa_actual).order_by('nombre_razon_social')
    sucursales = Sucursal.objects.filter(empresa=empresa_actual).order_by('nombre')

    return render(request, 'recursos_humanos/lista_asistencias_dia.html', {
        'empresa': empresa_actual,
        'page_obj': page_obj,
        'total_asistencias_dia': len(filas_dia),
        'fecha_consulta': fecha_consulta.strftime('%Y-%m-%d'),
        'fecha_consulta_obj': fecha_consulta,
        'es_hoy': fecha_consulta == hoy,
        'contratistas': contratistas,
        'sucursales': sucursales,
        'filtros': {
            'fecha': fecha_consulta.strftime('%Y-%m-%d'),
            'q': q,
            'contratista': f_contratista,
            'sucursal': f_sucursal,
        },
    })


@login_required(login_url='/login/')
@require_hr_permission('dashboard_asistencias', 'ver')
def dashboard_asistencias(request):
    """Dashboard ejecutivo de Asistencias con KPIs, barra de distribución y gráfica Rose por día o periodo."""
    from datetime import time as dt_time
    from preferencias.models import Sucursal

    empresa_actual = get_empresa_actual(request)
    hoy = timezone.localdate()

    periodo = (request.GET.get('periodo') or 'hoy').strip()
    fecha_inicio_raw = (request.GET.get('fecha_inicio') or '').strip()
    fecha_fin_raw = (request.GET.get('fecha_fin') or '').strip()

    if periodo == 'ayer':
        fecha_inicio = hoy - timedelta(days=1)
        fecha_fin = fecha_inicio
    elif periodo == 'esta_semana':
        fecha_inicio = hoy - timedelta(days=hoy.weekday())
        fecha_fin = hoy
    elif periodo == 'este_mes':
        fecha_inicio = hoy.replace(day=1)
        fecha_fin = hoy
    elif periodo == 'mes_pasado':
        primer_dia_mes_actual = hoy.replace(day=1)
        fecha_fin = primer_dia_mes_actual - timedelta(days=1)
        fecha_inicio = fecha_fin.replace(day=1)
    elif periodo == 'personalizado' and fecha_inicio_raw and fecha_fin_raw:
        try:
            fecha_inicio = datetime.strptime(fecha_inicio_raw, '%Y-%m-%d').date()
            fecha_fin = datetime.strptime(fecha_fin_raw, '%Y-%m-%d').date()
            if fecha_fin < fecha_inicio:
                fecha_inicio, fecha_fin = fecha_fin, fecha_inicio
        except ValueError:
            periodo = 'hoy'
            fecha_inicio = hoy
            fecha_fin = hoy
    else:
        periodo = 'hoy'
        fecha_inicio = hoy
        fecha_fin = hoy

    f_contratista = (request.GET.get('contratista') or '').strip()
    f_sucursal = (request.GET.get('sucursal') or '').strip()

    empleados_qs = Empleado.objects.filter(
        empresa=empresa_actual,
        estado__in=_ESTADOS_REPORTE_PERMITIDOS,
    ).select_related('tipo_turno', 'contratista', 'sucursal')

    if f_contratista:
        empleados_qs = empleados_qs.filter(contratista_id=f_contratista)
    if f_sucursal:
        empleados_qs = empleados_qs.filter(sucursal_id=f_sucursal)

    empleados_all = list(empleados_qs)
    # Excluir colaboradores cuya fecha de ingreso (o antigüedad) sea posterior al periodo consultado
    empleados_list = [
        e for e in empleados_all
        if not ((e.fecha_ingreso or e.fecha_antiguedad) and (e.fecha_ingreso or e.fecha_antiguedad) > fecha_fin)
    ]
    total_empleados = len(empleados_list)
    empleados_activos_count = sum(1 for e in empleados_list if e.estado == 'activo')
    empleados_vacaciones_count = sum(1 for e in empleados_list if e.estado == 'vacaciones')
    empleados_incapacidades_count = sum(1 for e in empleados_list if e.estado == 'incapacidades')

    config_jornada = ConfiguracionJornadaLaboral.objects.filter(empresa=empresa_actual).first()
    default_turno = TipoTurno.objects.filter(empresa=empresa_actual, activo=True).order_by('id').first()
    tz_actual = timezone.get_current_timezone()

    registros_qs = AsistenciaEmpleado.objects.filter(
        empresa=empresa_actual,
        empleado__in=empleados_list,
        fecha__gte=fecha_inicio - timedelta(days=1),
        fecha__lte=fecha_fin + timedelta(days=1),
    ).order_by('empleado_id', 'fecha', 'fecha_hora')

    regs_por_empleado = defaultdict(list)
    for reg in registros_qs:
        regs_por_empleado[reg.empleado_id].append(reg)

    dias_por_emp = {}
    for emp in empleados_list:
        dias_emp, _ = _agrupar_asistencias_por_dia(regs_por_empleado.get(emp.id, []))
        dias_por_emp[emp.id] = {d['fecha']: d for d in dias_emp}

    fecha_limite_eval = min(fecha_fin, hoy)
    dias_rango = []
    if fecha_inicio <= fecha_limite_eval:
        cursor = fecha_inicio
        while cursor <= fecha_limite_eval:
            dias_rango.append(cursor)
            cursor += timedelta(days=1)

    asistencias_puntuales = 0
    asistencias_total = 0
    retardos = 0
    faltas = 0
    vacaciones_permisos = 0
    incapacidades_cnt = 0

    entradas_registradas = 0
    salidas_comer = 0
    regresos_comer = 0
    salidas_laboral = 0
    depto_stats = defaultdict(lambda: {
        'asistencias': 0,
        'retardos': 0,
        'faltas': 0,
        'vacaciones_permisos': 0,
        'incapacidades': 0,
    })
    kpi_detalles = {
        'empleados': [
            {
                'num_empleado': e.num_empleado or '--',
                'nombre': f"{e.nombre} {e.apellido_paterno} {e.apellido_materno or ''}".strip(),
                'departamento': (e.departamento or '').strip() or 'Sin Área / Depto.',
                'puesto': e.puesto or '--',
                'estado': _ESTADOS_REPORTE_LABELS.get((e.estado or '').lower(), e.get_estado_display()),
                'fecha_ingreso': (e.fecha_ingreso or e.fecha_antiguedad).strftime('%d/%m/%Y') if (e.fecha_ingreso or e.fecha_antiguedad) else '--',
            }
            for e in empleados_list
        ],
        'asistencias': [],
        'faltas': [],
        'vacaciones': [],
        'incapacidades': [],
    }

    # Conteo de checadas reales dentro de todo el rango seleccionado
    all_days_count = (fecha_fin - fecha_inicio).days + 1
    for offset in range(max(0, all_days_count)):
        d_cur = fecha_inicio + timedelta(days=offset)
        for emp in empleados_list:
            dia_info = dias_por_emp.get(emp.id, {}).get(d_cur)
            if not dia_info:
                continue
            if dia_info.get('entrada_laboral'):
                entradas_registradas += 1
            if dia_info.get('salida_comer'):
                salidas_comer += 1
            if dia_info.get('regreso_comer'):
                regresos_comer += 1
            if dia_info.get('salida_laboral'):
                salidas_laboral += 1

    ausencias_por_emp_dia = defaultdict(dict)
    if empleados_list and dias_rango:
        aus_dash_qs = AusenciaEmpleado.objects.filter(
            empresa=empresa_actual,
            empleado__in=empleados_list,
            estado='aprobada',
            fecha_inicio__lte=dias_rango[-1],
            fecha_fin__gte=dias_rango[0],
        ).order_by('fecha_inicio', 'id')
        for aus in aus_dash_qs:
            d_ini_a = max(dias_rango[0], aus.fecha_inicio)
            d_fin_a = min(dias_rango[-1], aus.fecha_fin)
            cur_a = d_ini_a
            while cur_a <= d_fin_a:
                ausencias_por_emp_dia[aus.empleado_id][cur_a] = (aus.tipo, _format_descripcion_ausencia(aus))
                cur_a += timedelta(days=1)

    # Clasificación por día evaluado (Asistencias, Retardos, Faltas, Vacaciones/Permisos/Otros)
    vigencias_dash_cache = {}
    for d_cur in dias_rango:
        d_cur_str = d_cur.strftime('%d/%m/%Y')
        for emp in empleados_list:
            fecha_alta_emp = emp.fecha_ingreso or emp.fecha_antiguedad
            dia_info = dias_por_emp.get(emp.id, {}).get(d_cur)
            if fecha_alta_emp and d_cur < fecha_alta_emp and not (dia_info and dia_info.get('todos')):
                continue

            emp_nom = f"{emp.nombre} {emp.apellido_paterno} {emp.apellido_materno or ''}".strip()
            depto_nom = (emp.departamento or '').strip() or 'Sin Área / Depto.'
            turno_emp = emp.tipo_turno or default_turno
            turno_nom = turno_emp.nombre if turno_emp else 'General'
            _, _, dias_set_dia = _resolver_regla_jornada_fecha(
                empresa_actual,
                turno_emp,
                d_cur,
                config_jornada=config_jornada,
                vigencias_cache=vigencias_dash_cache,
            )
            es_descanso_dia = d_cur.weekday() not in dias_set_dia
            if es_descanso_dia and not (dia_info and dia_info.get('todos')):
                continue

            aus_info_dia = ausencias_por_emp_dia.get(emp.id, {}).get(d_cur)
            aus_tipo_dia = aus_info_dia[0] if aus_info_dia else None
            aus_desc_dia = aus_info_dia[1] if aus_info_dia else ''

            if aus_tipo_dia in ('vacaciones', 'permiso'):
                vacaciones_permisos += 1
                depto_stats[depto_nom]['vacaciones_permisos'] += 1
                kpi_detalles['vacaciones'].append({
                    'fecha': d_cur_str,
                    'nombre': emp_nom,
                    'departamento': depto_nom,
                    'tipo': _ESTADOS_REPORTE_LABELS.get(aus_tipo_dia, aus_tipo_dia.title()),
                    'descripcion': aus_desc_dia or 'Ausencia registrada',
                })
                continue
            if aus_tipo_dia == 'incapacidades':
                incapacidades_cnt += 1
                depto_stats[depto_nom]['incapacidades'] += 1
                kpi_detalles['incapacidades'].append({
                    'fecha': d_cur_str,
                    'nombre': emp_nom,
                    'departamento': depto_nom,
                    'tipo': 'Incapacidades',
                    'descripcion': aus_desc_dia or 'Ausencia registrada',
                })
                continue

            if emp.estado in ('vacaciones', 'permiso'):
                vacaciones_permisos += 1
                depto_stats[depto_nom]['vacaciones_permisos'] += 1
                kpi_detalles['vacaciones'].append({
                    'fecha': d_cur_str,
                    'nombre': emp_nom,
                    'departamento': depto_nom,
                    'tipo': _ESTADOS_REPORTE_LABELS.get(emp.estado, emp.get_estado_display()),
                    'descripcion': 'Estado actual del empleado',
                })
                continue
            if emp.estado == 'incapacidades':
                incapacidades_cnt += 1
                depto_stats[depto_nom]['incapacidades'] += 1
                kpi_detalles['incapacidades'].append({
                    'fecha': d_cur_str,
                    'nombre': emp_nom,
                    'departamento': depto_nom,
                    'tipo': 'Incapacidades',
                    'descripcion': 'Estado actual del empleado',
                })
                continue

            if dia_info and dia_info.get('todos'):
                reg_ent = dia_info.get('entrada_laboral')
                if reg_ent:
                    if turno_emp and turno_emp.hora_entrada:
                        hora_ent = turno_emp.hora_entrada
                        tol_min = int(turno_emp.tolerancia_entrada_minutos or 0)
                    else:
                        hora_ent = dt_time(8, 0)
                        tol_min = int(config_jornada.minutos_tolerancia or 10) if config_jornada else 10

                    limite_naive = datetime.combine(d_cur, hora_ent) + timedelta(minutes=max(0, tol_min))
                    limite_dt = timezone.make_aware(limite_naive, tz_actual)
                    entrada_local = timezone.localtime(reg_ent.fecha_hora, tz_actual)
                    hora_ent_str = entrada_local.strftime('%H:%M')
                    if entrada_local > limite_dt:
                        retardos += 1
                        depto_stats[depto_nom]['retardos'] += 1
                        estatus_asist = 'Retardo'
                    else:
                        asistencias_puntuales += 1
                        depto_stats[depto_nom]['asistencias'] += 1
                        estatus_asist = 'Puntual'
                else:
                    asistencias_puntuales += 1
                    depto_stats[depto_nom]['asistencias'] += 1
                    hora_ent_str = '--'
                    estatus_asist = 'Puntual'
                asistencias_total += 1
                kpi_detalles['asistencias'].append({
                    'fecha': d_cur_str,
                    'nombre': emp_nom,
                    'departamento': depto_nom,
                    'hora_entrada': hora_ent_str,
                    'estatus': estatus_asist,
                    'turno': turno_nom,
                })
            else:
                # Día hábil configurado en el turno/empresa sin registro para empleado activo
                _, _, dias_lab_set = _resolver_regla_jornada_fecha(
                    empresa_actual, turno_emp, d_cur, config_jornada=config_jornada, vigencias_cache=vigencias_dash_cache
                )
                if d_cur.weekday() in dias_lab_set:
                    faltas += 1
                    depto_stats[depto_nom]['faltas'] += 1
                    kpi_detalles['faltas'].append({
                        'fecha': d_cur_str,
                        'nombre': emp_nom,
                        'departamento': depto_nom,
                        'puesto': emp.puesto or '--',
                        'turno': turno_nom,
                    })

    otros_total = vacaciones_permisos + incapacidades_cnt
    total_dist = asistencias_puntuales + retardos + faltas + otros_total
    if total_dist > 0:
        pct_asistencias = round((asistencias_puntuales / total_dist) * 100, 1)
        pct_retardos = round((retardos / total_dist) * 100, 1)
        pct_faltas = round((faltas / total_dist) * 100, 1)
        pct_vacaciones = round((vacaciones_permisos / total_dist) * 100, 1)
        pct_incapacidades = round(max(0.0, 100.0 - pct_asistencias - pct_retardos - pct_faltas - pct_vacaciones), 1)
    else:
        pct_asistencias = pct_retardos = pct_faltas = pct_vacaciones = pct_incapacidades = 0.0

    total_checadas_rose = entradas_registradas + salidas_comer + regresos_comer + salidas_laboral
    rose_labels = [
        'Entradas Registradas',
        'Salidas a Comer',
        'Regresos de Comer',
        'Salidas Laborales',
    ]
    rose_data = [
        entradas_registradas,
        salidas_comer,
        regresos_comer,
        salidas_laboral,
    ]

    deptos_ordenados = sorted(
        depto_stats.items(),
        key=lambda kv: (
            kv[1]['asistencias']
            + kv[1]['retardos']
            + kv[1]['faltas']
            + kv[1]['vacaciones_permisos']
            + kv[1]['incapacidades']
        ),
        reverse=True,
    )
    depto_labels = [k for k, _ in deptos_ordenados]
    depto_asistencias = [v['asistencias'] for _, v in deptos_ordenados]
    depto_retardos = [v['retardos'] for _, v in deptos_ordenados]
    depto_faltas = [v['faltas'] for _, v in deptos_ordenados]
    depto_vacaciones = [v['vacaciones_permisos'] for _, v in deptos_ordenados]
    depto_incapacidades = [v['incapacidades'] for _, v in deptos_ordenados]

    contratistas = Contratista.objects.filter(empresa=empresa_actual).order_by('nombre_razon_social')
    sucursales = Sucursal.objects.filter(empresa=empresa_actual).order_by('nombre')

    return render(request, 'recursos_humanos/dashboard_asistencias.html', {
        'empresa': empresa_actual,
        'periodo': periodo,
        'fecha_inicio_str': fecha_inicio.strftime('%Y-%m-%d'),
        'fecha_fin_str': fecha_fin.strftime('%Y-%m-%d'),
        'es_un_dia': fecha_inicio == fecha_fin,
        'dias_evaluados': len(dias_rango),
        'f_contratista': f_contratista,
        'f_sucursal': f_sucursal,
        'contratistas': contratistas,
        'sucursales': sucursales,
        'kpis': {
            'total_empleados': total_empleados,
            'empleados_activos': empleados_activos_count,
            'asistencias_total': asistencias_total,
            'asistencias_puntuales': asistencias_puntuales,
            'retardos': retardos,
            'faltas': faltas,
            'vacaciones_permisos': vacaciones_permisos,
            'incapacidades': incapacidades_cnt,
            'otros_total': otros_total,
        },
        'distribucion': {
            'total': total_dist,
            'pct_asistencias': pct_asistencias,
            'pct_retardos': pct_retardos,
            'pct_faltas': pct_faltas,
            'pct_vacaciones': pct_vacaciones,
            'pct_incapacidades': pct_incapacidades,
        },
        'checadas_totales': {
            'total': total_checadas_rose,
            'entradas': entradas_registradas,
            'salidas_comer': salidas_comer,
            'regresos_comer': regresos_comer,
            'salidas_laboral': salidas_laboral,
        },
        'chart_rose_labels_json': json.dumps(rose_labels),
        'chart_rose_data_json': json.dumps(rose_data),
        'chart_depto_labels_json': json.dumps(depto_labels),
        'chart_depto_asistencias_json': json.dumps(depto_asistencias),
        'chart_depto_retardos_json': json.dumps(depto_retardos),
        'chart_depto_faltas_json': json.dumps(depto_faltas),
        'chart_depto_vacaciones_json': json.dumps(depto_vacaciones),
        'chart_depto_incapacidades_json': json.dumps(depto_incapacidades),
        'total_deptos': len(depto_labels),
        'kpi_detalles_json': json.dumps(kpi_detalles),
    })


@login_required(login_url='/login/')
@require_hr_permission('empleados', 'ver_registro', json_response=True)
def obtener_registro_empleado_json(request, id):
    """Retorna en JSON los datos de biometría, dispositivo e historial de cambios para el modal Registro."""
    empresa_actual = get_empresa_actual(request)
    empleado = get_object_or_404(Empleado, id=id, empresa=empresa_actual)

    solicitudes_qs = (
        SolicitudCambioAsistencia.objects.filter(empresa=empresa_actual, empleado=empleado)
        .select_related('solicitado_por')
        .order_by('-fecha_solicitud', '-id')
    )

    solicitudes_data = []
    for sol in solicitudes_qs:
        solicitudes_data.append({
            'id': sol.id,
            'estado': sol.estado,
            'fecha_orig_iso': sol.fecha_original.strftime('%Y-%m-%d'),
            'fecha_dest_iso': sol.fecha_destino.strftime('%Y-%m-%d'),
            'fecha_orig_str': sol.fecha_original.strftime('%d/%m/%Y'),
            'fecha_dest_str': sol.fecha_destino.strftime('%d/%m/%Y'),
            'misma_fecha': sol.fecha_original == sol.fecha_destino,
            'solicitante': sol.solicitante_nombre or 'Administrador',
            'fecha_solicitud': timezone.localtime(sol.fecha_solicitud).strftime('%d/%m/%Y %H:%M:%S') if sol.fecha_solicitud else '',
            'notas': sol.notas_observaciones or '',
            'resumen_cambios': sol.resumen_cambios or [],
            'similitud_facial': round(float(sol.similitud_facial), 1) if sol.similitud_facial is not None else None,
            'prueba_vida_superada': bool(sol.prueba_vida_superada),
            'nombre_colaborador_snapshot': sol.nombre_colaborador_snapshot or '',
            'num_empleado_snapshot': sol.num_empleado_snapshot or '',
            'respondido_en': timezone.localtime(sol.respondido_en).strftime('%d/%m/%Y %H:%M:%S') if sol.respondido_en else '',
            'dispositivo_nombre': sol.dispositivo_nombre or 'Vinculado',
            'dispositivo_token_corto': (sol.dispositivo_token[:8].upper() if sol.dispositivo_token else ''),
            'ip_address': sol.ip_address or '--',
            'texto_consentimiento': sol.texto_consentimiento or '',
            'firma_url': sol.firma_colaborador.url if sol.firma_colaborador else '',
            'motivo_rechazo': sol.motivo_rechazo or '',
        })

    nombre_completo = f"{empleado.nombre} {empleado.apellido_paterno} {empleado.apellido_materno or ''}".strip()
    return JsonResponse({
        'success': True,
        'empleado': {
            'id': empleado.id,
            'nombre_completo': nombre_completo,
            'num_empleado': empleado.num_empleado or '',
            'foto_referencia_url': empleado.foto_referencia.url if empleado.foto_referencia else '',
            'tiene_descriptor': bool(empleado.descriptor_facial),
            'rostro_registrado_en': timezone.localtime(empleado.rostro_registrado_en).strftime('%d/%m/%Y %H:%M') if empleado.rostro_registrado_en else '',
            'consentimiento_biometrico_aceptado': bool(empleado.consentimiento_biometrico_aceptado),
            'consentimiento_biometrico_fecha': timezone.localtime(empleado.consentimiento_biometrico_fecha).strftime('%d/%m/%Y %H:%M') if empleado.consentimiento_biometrico_fecha else '',
            'consentimiento_biometrico_ip': empleado.consentimiento_biometrico_ip or '',
            'consentimiento_biometrico_version': empleado.consentimiento_biometrico_version or '',
            'tiene_dispositivo': bool(empleado.dispositivo_token),
            'dispositivo_nombre': empleado.dispositivo_nombre or 'Teléfono Vinculado',
            'dispositivo_token_corto': empleado.dispositivo_token[:8].upper() if empleado.dispositivo_token else '',
            'dispositivo_vinculado_en': timezone.localtime(empleado.dispositivo_vinculado_en).strftime('%d/%m/%Y %H:%M') if empleado.dispositivo_vinculado_en else '',
        },
        'solicitudes': solicitudes_data,
    })


@login_required(login_url='/login/')
@require_hr_permission('ausencias', 'ver')
def ausencias_asistencias(request):
    """Vista de Ausencias (Vacaciones, Incapacidades y Permisos) del módulo Asistencias."""
    from django.core.paginator import Paginator
    from django.db.models import Q

    empresa_actual = get_empresa_actual(request)
    q = (request.GET.get('q') or '').strip()
    tipo_filtro = (request.GET.get('tipo') or '').strip()
    estado_filtro = (request.GET.get('estado') or '').strip()
    fecha_inicio_raw = (request.GET.get('fecha_inicio') or '').strip()
    fecha_fin_raw = (request.GET.get('fecha_fin') or '').strip()

    ausencias_qs = (
        AusenciaEmpleado.objects.filter(empresa=empresa_actual)
        .select_related(
            'empleado', 'empleado__contratista', 'empleado__supervisor_empleado',
            'registrado_por', 'aprobado_jefe_por', 'aprobado_admin_por', 'rechazado_por',
        )
        .order_by('-fecha_inicio', '-id')
    )

    if q:
        ausencias_qs = ausencias_qs.filter(
            Q(empleado__nombre__icontains=q)
            | Q(empleado__apellido_paterno__icontains=q)
            | Q(empleado__apellido_materno__icontains=q)
            | Q(empleado__num_empleado__icontains=q)
            | Q(descripcion__icontains=q)
        )
    if tipo_filtro:
        ausencias_qs = ausencias_qs.filter(tipo=tipo_filtro)
    if estado_filtro:
        ausencias_qs = ausencias_qs.filter(estado=estado_filtro)
    if fecha_inicio_raw:
        try:
            f_ini = datetime.strptime(fecha_inicio_raw, '%Y-%m-%d').date()
            ausencias_qs = ausencias_qs.filter(fecha_fin__gte=f_ini)
        except ValueError:
            fecha_inicio_raw = ''
    if fecha_fin_raw:
        try:
            f_fin = datetime.strptime(fecha_fin_raw, '%Y-%m-%d').date()
            ausencias_qs = ausencias_qs.filter(fecha_inicio__lte=f_fin)
        except ValueError:
            fecha_fin_raw = ''

    paginator = Paginator(ausencias_qs, 25)
    page_obj = paginator.get_page(request.GET.get('page'))
    cfg_aus = ConfiguracionJornadaLaboral.objects.filter(empresa=empresa_actual).first()
    vig_aus_cache = {}
    for aus_item in page_obj:
        aus_item.dias_efectivos = _contar_dias_ausencia_efectivos(
            empresa_actual, aus_item.empleado, aus_item.fecha_inicio, aus_item.fecha_fin,
            config_jornada=cfg_aus, vigencias_cache=vig_aus_cache,
        )

    empleados_select = Empleado.objects.filter(
        empresa=empresa_actual,
        estado__in=_ESTADOS_REPORTE_PERMITIDOS,
    ).order_by('nombre', 'apellido_paterno', 'apellido_materno')

    return render(request, 'recursos_humanos/ausencias_asistencias.html', {
        'empresa': empresa_actual,
        'page_obj': page_obj,
        'empleados_select': empleados_select,
        'tipos_ausencia': AusenciaEmpleado.TIPO_CHOICES,
        'estados_ausencia': AusenciaEmpleado.ESTADO_CHOICES,
        'filtros': {
            'q': q,
            'tipo': tipo_filtro,
            'estado': estado_filtro,
            'fecha_inicio': fecha_inicio_raw,
            'fecha_fin': fecha_fin_raw,
        },
    })


@login_required(login_url='/login/')
@_require_any_hr_permission([('ausencias', 'crear'), ('ausencias', 'editar')], json_response=True)
@require_POST
def guardar_ausencia_ajax(request):
    """Crea o edita una ausencia de empleado (Vacaciones, Incapacidades, Permiso)."""
    empresa_actual = get_empresa_actual(request)
    ausencia_id = (request.POST.get('ausencia_id') or '').strip()
    perm_accion = 'editar' if ausencia_id else 'crear'
    if not user_has_hr_permission(request, 'ausencias', perm_accion):
        return JsonResponse({'success': False, 'error': 'No tienes permiso para realizar esta acción.'}, status=403)
    empleado_id = (request.POST.get('empleado_id') or '').strip()
    tipo = (request.POST.get('tipo') or '').strip()
    fecha_inicio_raw = (request.POST.get('fecha_inicio') or '').strip()
    fecha_fin_raw = (request.POST.get('fecha_fin') or '').strip()
    descripcion = (request.POST.get('descripcion') or '').strip()

    tipos_validos = {k for k, _ in AusenciaEmpleado.TIPO_CHOICES}
    if tipo not in tipos_validos:
        return JsonResponse({'success': False, 'error': 'Tipo de ausencia inválido.'}, status=400)

    if not empleado_id:
        return JsonResponse({'success': False, 'error': 'Selecciona un empleado.'}, status=400)

    empleado = get_object_or_404(Empleado, id=empleado_id, empresa=empresa_actual)

    try:
        fecha_inicio = datetime.strptime(fecha_inicio_raw, '%Y-%m-%d').date()
        fecha_fin = datetime.strptime(fecha_fin_raw, '%Y-%m-%d').date()
    except ValueError:
        return JsonResponse({'success': False, 'error': 'Fechas inválidas para el periodo de ausencia.'}, status=400)

    if fecha_fin < fecha_inicio:
        return JsonResponse({'success': False, 'error': 'La fecha de fin no puede ser anterior a la fecha de inicio.'}, status=400)

    if _contar_dias_ausencia_efectivos(empresa_actual, empleado, fecha_inicio, fecha_fin) <= 0:
        return JsonResponse({
            'success': False,
            'error': 'El periodo seleccionado corresponde únicamente a días de descanso según el turno del colaborador.',
        }, status=400)

    serie_folio_incapacidad = ''
    certificado_incapacidad = None
    if tipo == 'incapacidades':
        serie_folio_incapacidad, certificado_incapacidad, err_incap = _validar_datos_incapacidad(
            request, require_file=False
        )
        if err_incap:
            return JsonResponse({'success': False, 'error': err_incap}, status=400)

    if ausencia_id:
        ausencia = get_object_or_404(AusenciaEmpleado, id=ausencia_id, empresa=empresa_actual)
        ausencia.empleado = empleado
        ausencia.tipo = tipo
        ausencia.fecha_inicio = fecha_inicio
        ausencia.fecha_fin = fecha_fin
        ausencia.descripcion = descripcion
        ausencia.serie_folio_incapacidad = serie_folio_incapacidad if tipo == 'incapacidades' else ''
        if tipo != 'incapacidades':
            ausencia.certificado_incapacidad = None
        elif certificado_incapacidad is not None:
            ausencia.certificado_incapacidad = certificado_incapacidad
        ausencia.save()
    else:
        ausencia = AusenciaEmpleado.objects.create(
            empresa=empresa_actual,
            empleado=empleado,
            tipo=tipo,
            fecha_inicio=fecha_inicio,
            fecha_fin=fecha_fin,
            descripcion=descripcion,
            serie_folio_incapacidad=serie_folio_incapacidad,
            certificado_incapacidad=certificado_incapacidad,
            registrado_por=request.user,
        )

    return JsonResponse({'success': True, 'id': ausencia.id})


@login_required(login_url='/login/')
@require_hr_permission('ausencias', 'eliminar', json_response=True)
@require_POST
def eliminar_ausencia_ajax(request, ausencia_id):
    """Elimina un registro de ausencia de empleado."""
    empresa_actual = get_empresa_actual(request)
    ausencia = get_object_or_404(AusenciaEmpleado, id=ausencia_id, empresa=empresa_actual)
    ausencia.delete()
    return JsonResponse({'success': True})


@login_required(login_url='/login/')
@require_hr_permission('ausencias', 'exportador')
def exportar_ausencias_excel(request):
    """Exporta las ausencias registradas a Excel con el mismo estilo que el reporte de asistencias."""
    from django.db.models import Q

    empresa_actual = get_empresa_actual(request)
    q = (request.GET.get('q') or '').strip()
    tipo_filtro = (request.GET.get('tipo') or '').strip()
    estado_filtro = (request.GET.get('estado') or '').strip()
    fecha_inicio_raw = (request.GET.get('fecha_inicio') or '').strip()
    fecha_fin_raw = (request.GET.get('fecha_fin') or '').strip()

    ausencias_qs = (
        AusenciaEmpleado.objects.filter(empresa=empresa_actual)
        .select_related(
            'empleado', 'empleado__contratista', 'empleado__supervisor_empleado',
            'registrado_por', 'aprobado_jefe_por', 'aprobado_admin_por', 'rechazado_por',
        )
        .order_by('-fecha_inicio', '-id')
    )

    if q:
        ausencias_qs = ausencias_qs.filter(
            Q(empleado__nombre__icontains=q)
            | Q(empleado__apellido_paterno__icontains=q)
            | Q(empleado__apellido_materno__icontains=q)
            | Q(empleado__num_empleado__icontains=q)
            | Q(descripcion__icontains=q)
        )
    if tipo_filtro:
        ausencias_qs = ausencias_qs.filter(tipo=tipo_filtro)
    if estado_filtro:
        ausencias_qs = ausencias_qs.filter(estado=estado_filtro)
    if fecha_inicio_raw:
        try:
            f_ini = datetime.strptime(fecha_inicio_raw, '%Y-%m-%d').date()
            ausencias_qs = ausencias_qs.filter(fecha_fin__gte=f_ini)
        except ValueError:
            fecha_inicio_raw = ''
    if fecha_fin_raw:
        try:
            f_fin = datetime.strptime(fecha_fin_raw, '%Y-%m-%d').date()
            ausencias_qs = ausencias_qs.filter(fecha_inicio__lte=f_fin)
        except ValueError:
            fecha_fin_raw = ''

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Ausencias"

    fill_brand = PatternFill(start_color="00B8B9", end_color="00B8B9", fill_type="solid")
    fill_sub = PatternFill(start_color="1A252F", end_color="1A252F", fill_type="solid")
    font_header = Font(bold=True, color="FFFFFF", size=10)
    font_title = Font(bold=True, size=13, color="1A252F")
    font_sub = Font(size=10, color="475569")
    font_cell = Font(size=10, color="1E293B")
    thin_border = Border(
        left=Side(style='thin', color='CBD5E1'),
        right=Side(style='thin', color='CBD5E1'),
        top=Side(style='thin', color='CBD5E1'),
        bottom=Side(style='thin', color='CBD5E1'),
    )

    headers = [
        "No. Empleado",
        "Nombre del Trabajador",
        "CURP",
        "RFC",
        "Puesto",
        "Departamento",
        "Contratista",
        "Tipo de Ausencia",
        "Fecha Inicio",
        "Fecha Fin",
        "Días",
        "Descripción / Nota",
        "Registrado por",
        "Fecha Registro",
    ]
    dark_headers = {
        "No. Empleado",
        "Nombre del Trabajador",
        "CURP",
        "RFC",
        "Puesto",
        "Departamento",
        "Contratista",
    }

    empresa_nom = empresa_actual.nombre if empresa_actual else "Empresa"
    ws['A1'] = f"Reporte de Ausencias — {empresa_nom}"
    ws['A1'].font = font_title
    partes_sub = [f"Generado el {timezone.localtime().strftime('%d/%m/%Y %H:%M')}"]
    if tipo_filtro:
        partes_sub.append(f"Tipo: {dict(AusenciaEmpleado.TIPO_CHOICES).get(tipo_filtro, tipo_filtro)}")
    if fecha_inicio_raw or fecha_fin_raw:
        partes_sub.append(f"Periodo: {fecha_inicio_raw or '--'} al {fecha_fin_raw or '--'}")
    ws['A2'] = " | ".join(partes_sub)
    ws['A2'].font = font_sub

    ws.append([])
    ws.append(headers)
    header_row = 4
    ws.row_dimensions[header_row].height = 24
    for col_idx, header_name in enumerate(headers, start=1):
        cell = ws.cell(row=header_row, column=col_idx)
        cell.fill = fill_sub if header_name in dark_headers else fill_brand
        cell.font = font_header
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = thin_border

    left_cols = {2, 5, 6, 7, 12}
    wrap_cols = {2, 12}
    ausencias_list = list(ausencias_qs.select_related('empleado__tipo_turno'))
    cfg_exp = ConfiguracionJornadaLaboral.objects.filter(empresa=empresa_actual).first()
    vig_exp_cache = {}
    if ausencias_list:
        for r_idx, aus in enumerate(ausencias_list, start=header_row + 1):
            emp = aus.empleado
            dias_ef = _contar_dias_ausencia_efectivos(
                empresa_actual, emp, aus.fecha_inicio, aus.fecha_fin,
                config_jornada=cfg_exp, vigencias_cache=vig_exp_cache,
            )
            nombre_emp = f"{emp.nombre} {emp.apellido_paterno} {emp.apellido_materno or ''}".strip()
            reg_por = (
                (aus.registrado_por.get_full_name() or aus.registrado_por.username)
                if aus.registrado_por
                else '--'
            )
            vals = [
                emp.num_empleado or '--',
                nombre_emp or '--',
                emp.curp or '--',
                emp.rfc or '--',
                emp.puesto or '--',
                emp.departamento or '--',
                emp.contratista.nombre_razon_social if emp.contratista else '--',
                aus.get_tipo_display(),
                aus.fecha_inicio.strftime('%d/%m/%Y') if aus.fecha_inicio else '--',
                aus.fecha_fin.strftime('%d/%m/%Y') if aus.fecha_fin else '--',
                dias_ef,
                _format_descripcion_ausencia(aus) or '--',
                reg_por,
                timezone.localtime(aus.fecha_creacion).strftime('%d/%m/%Y %H:%M') if aus.fecha_creacion else '--',
            ]
            for c_idx, val in enumerate(vals, start=1):
                c = ws.cell(row=r_idx, column=c_idx, value=val)
                c.border = thin_border
                c.font = font_cell
                c.alignment = Alignment(
                    horizontal="left" if c_idx in left_cols else "center",
                    vertical="center",
                    wrap_text=(c_idx in wrap_cols),
                )
    else:
        ws.merge_cells(start_row=header_row + 1, start_column=1, end_row=header_row + 1, end_column=len(headers))
        c = ws.cell(row=header_row + 1, column=1, value="No se encontraron ausencias con los filtros seleccionados.")
        c.alignment = Alignment(horizontal="center", vertical="center")
        c.font = Font(italic=True, color="64748B")

    widths = {
        "No. Empleado": 15,
        "Nombre del Trabajador": 32,
        "CURP": 21,
        "RFC": 16,
        "Puesto": 22,
        "Departamento": 22,
        "Contratista": 26,
        "Tipo de Ausencia": 18,
        "Fecha Inicio": 15,
        "Fecha Fin": 15,
        "Días": 10,
        "Descripción / Nota": 38,
        "Registrado por": 22,
        "Fecha Registro": 19,
    }
    for col_idx, header_name in enumerate(headers, start=1):
        ws.column_dimensions[get_column_letter(col_idx)].width = widths.get(header_name, 18)

    ws.freeze_panes = "A5"
    filename = f"Reporte_Ausencias_{timezone.localdate():%Y%m%d}.xlsx"
    resp = HttpResponse(content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    resp['Content-Disposition'] = f'attachment; filename="{filename}"'
    wb.save(resp)
    return resp


@login_required(login_url='/login/')
@require_hr_permission('empleados', 'editar_asistencias', json_response=True)
@require_POST
def crear_asistencia_dia_ajax(request, id):
    """Crea una solicitud de nueva asistencia manual pendiente de aprobación por el colaborador en Comunicados."""
    empresa_actual = get_empresa_actual(request)
    empleado = get_object_or_404(Empleado, id=id, empresa=empresa_actual)

    fecha_str = (request.POST.get('fecha') or '').strip()
    try:
        fecha_jornada = datetime.strptime(fecha_str, '%Y-%m-%d').date()
    except ValueError:
        return JsonResponse({'success': False, 'error': 'La fecha de jornada no es válida.'}, status=400)

    if AsistenciaEmpleado.objects.filter(empresa=empresa_actual, empleado=empleado, fecha=fecha_jornada).exists():
        return JsonResponse({
            'success': False,
            'error': f'Ya existen registros de asistencia para el {fecha_jornada.strftime("%d/%m/%Y")}. Usa el botón Editar en ese día.'
        }, status=400)

    notas = (request.POST.get('notas') or '').strip()
    al_menos_uno = False
    movs_propuestos = {}
    parsed_horas = {}

    for tipo in _TIPOS_ORDEN:
        hora_raw = (request.POST.get(f'{tipo}_hora') or '').strip()
        fecha_raw = (request.POST.get(f'{tipo}_fecha') or '').strip()
        if not hora_raw:
            movs_propuestos[tipo] = None
            continue

        al_menos_uno = True
        hora_obj = _parsear_hora(hora_raw)
        if not hora_obj:
            return JsonResponse({'success': False, 'error': f'Hora inválida en {tipo.replace("_", " ")}.'}, status=400)
        parsed_horas[tipo] = hora_obj

        fecha_mov = None
        if fecha_raw:
            try:
                fecha_mov = datetime.strptime(fecha_raw, '%Y-%m-%d').date()
            except ValueError:
                return JsonResponse({'success': False, 'error': f'Fecha inválida en {tipo.replace("_", " ")}.'}, status=400)

        movs_propuestos[tipo] = {
            'fecha': fecha_mov.strftime('%Y-%m-%d') if fecha_mov else '',
            'hora': hora_obj.strftime('%H:%M:%S'),
            'latitud': '',
            'longitud': '',
        }

    if not al_menos_uno:
        return JsonResponse({'success': False, 'error': 'Ingresa al menos una hora de checada (Entrada, Comida o Salida).'}, status=400)

    entrada_hora = parsed_horas.get('entrada_laboral')
    for tipo in _TIPOS_ORDEN:
        m = movs_propuestos.get(tipo)
        if m and not m['fecha']:
            f_real = fecha_jornada
            if tipo != 'entrada_laboral' and entrada_hora and parsed_horas.get(tipo) and parsed_horas[tipo] < entrada_hora:
                f_real = fecha_jornada + timedelta(days=1)
            m['fecha'] = f_real.strftime('%Y-%m-%d')

    snapshot_original = _capturar_snapshot_dia(empresa_actual, empleado, fecha_jornada)
    snapshot_propuesto = {
        'fecha': fecha_jornada.strftime('%Y-%m-%d'),
        'notas': notas,
        'movimientos': movs_propuestos,
    }
    resumen_cambios = _construir_resumen_cambios(snapshot_original, snapshot_propuesto)

    solicitante_nombre = (request.user.get_full_name() or '').strip() or request.user.username

    solicitud = SolicitudCambioAsistencia.objects.create(
        empresa=empresa_actual,
        empleado=empleado,
        fecha_original=fecha_jornada,
        fecha_destino=fecha_jornada,
        estado='pendiente',
        solicitado_por=request.user,
        solicitante_nombre=solicitante_nombre,
        notas_observaciones=notas,
        datos_originales=snapshot_original,
        datos_propuestos=snapshot_propuesto,
        resumen_cambios=resumen_cambios,
    )

    nombre_emp = f"{empleado.nombre} {empleado.apellido_paterno}".strip()
    return JsonResponse({
        'success': True,
        'pendiente_aprobacion': True,
        'solicitud_id': solicitud.id,
        'message': (
            f'Solicitud de nueva asistencia enviada a {nombre_emp} para la jornada del {fecha_jornada.strftime("%d/%m/%Y")}. '
            'Se aplicará cuando el colaborador la apruebe con su rostro y firma en el módulo Comunicados.'
        )
    })


def _construir_contexto_acuse_stps(empresa_actual, empleado, fecha_inicio, fecha_fin):
    """Construye el diccionario de contexto del Acuse STPS para un empleado y rango de fechas."""
    fecha_alta = empleado.fecha_ingreso or empleado.fecha_antiguedad
    f_ini = max(fecha_inicio, fecha_alta) if fecha_alta and fecha_inicio < fecha_alta else fecha_inicio

    registros_qs = AsistenciaEmpleado.objects.filter(
        empresa=empresa_actual,
        empleado=empleado,
        fecha__gte=f_ini,
        fecha__lte=fecha_fin,
    ).order_by('fecha', 'fecha_hora') if f_ini <= fecha_fin else AsistenciaEmpleado.objects.none()

    resumen_dias, total_segundos = _agrupar_asistencias_por_dia(registros_qs)
    config_jornada = ConfiguracionJornadaLaboral.para_empresa(empresa_actual)
    turno_emp = _resolver_tipo_turno_empleado(empleado, empresa_actual)
    _aplicar_calculo_jornada_dias(resumen_dias, config_jornada, tipo_turno=turno_emp)

    resumen_map = {d['fecha']: d for d in resumen_dias}

    ausencias_map = {}
    if f_ini <= fecha_fin:
        aus_qs = AusenciaEmpleado.objects.filter(
            empresa=empresa_actual,
            empleado=empleado,
            estado='aprobada',
            fecha_inicio__lte=fecha_fin,
            fecha_fin__gte=f_ini,
        ).order_by('fecha_inicio', 'id')
        for aus in aus_qs:
            cur_a = max(f_ini, aus.fecha_inicio)
            end_a = min(fecha_fin, aus.fecha_fin)
            while cur_a <= end_a:
                ausencias_map[cur_a] = aus.get_tipo_display()
                cur_a += timedelta(days=1)

    dias_semana = {0: 'Lunes', 1: 'Martes', 2: 'Miércoles', 3: 'Jueves', 4: 'Viernes', 5: 'Sábado', 6: 'Domingo'}
    vig_cache = {}
    filas_stps = []

    total_ord_sec = 0
    total_ext_sec = 0
    dias_laborados = 0
    dias_descanso = 0
    dias_ausencia = 0
    dias_falta = 0
    hoy = timezone.localdate()

    cursor = f_ini
    while cursor <= fecha_fin:
        dia_info = resumen_map.get(cursor)
        _, _, dias_lab_set = _resolver_regla_jornada_fecha(
            empresa_actual, turno_emp, cursor, config_jornada=config_jornada, vigencias_cache=vig_cache
        )
        es_descanso_prog = cursor.weekday() not in dias_lab_set

        if dia_info and dia_info.get('todos'):
            dias_laborados += 1
            total_ord_sec += int(dia_info.get('segundos_ordinarios') or 0)
            total_ext_sec += int(dia_info.get('segundos_total_extras') or 0)

            def _fmt_mov(reg):
                if not reg:
                    return '--', ''
                h = timezone.localtime(reg.fecha_hora).strftime('%H:%M:%S')
                gps = f"{reg.latitud}, {reg.longitud}" if (reg.latitud is not None and reg.longitud is not None) else ''
                return h, gps

            ent_h, ent_gps = _fmt_mov(dia_info.get('entrada_laboral'))
            sal_c_h, _ = _fmt_mov(dia_info.get('salida_comer'))
            reg_c_h, _ = _fmt_mov(dia_info.get('regreso_comer'))
            sal_h, sal_gps = _fmt_mov(dia_info.get('salida_laboral'))
            reg_ref = dia_info['todos'][0]

            filas_stps.append({
                'fecha': cursor,
                'dia_nombre': dias_semana.get(cursor.weekday(), ''),
                'tipo_fila': 'laborado',
                'estatus': dia_info.get('estatus_jornada') or 'Normal',
                'entrada': ent_h,
                'salida_comer': sal_c_h,
                'regreso_comer': reg_c_h,
                'salida': sal_h,
                'gps': ent_gps or sal_gps or '--',
                'dispositivo': reg_ref.dispositivo_nombre or '--',
                'ip': reg_ref.ip_address or '--',
                'horas_netas': dia_info.get('horas_trabajadas') or '0h 00m',
                'horas_ord': dia_info.get('horas_ordinarias') or '0h 00m',
                'horas_ext': dia_info.get('horas_total_extras') or '0h 00m',
            })
        else:
            aus_label = ausencias_map.get(cursor)
            if not aus_label and empleado.estado in ('vacaciones', 'incapacidades', 'permiso'):
                aus_label = _ESTADOS_REPORTE_LABELS.get(empleado.estado, empleado.get_estado_display())

            if fecha_alta and cursor < fecha_alta:
                estatus_txt = 'Previo a ingreso'
                tipo_fila = 'descanso'
            elif es_descanso_prog:
                dias_descanso += 1
                estatus_txt = 'Descanso'
                tipo_fila = 'descanso'
            elif aus_label:
                dias_ausencia += 1
                estatus_txt = aus_label
                tipo_fila = 'ausencia'
            elif cursor <= hoy:
                dias_falta += 1
                estatus_txt = 'Falta'
                tipo_fila = 'falta'
            else:
                estatus_txt = 'Programado'
                tipo_fila = 'descanso'

            filas_stps.append({
                'fecha': cursor,
                'dia_nombre': dias_semana.get(cursor.weekday(), ''),
                'tipo_fila': tipo_fila,
                'estatus': estatus_txt,
                'entrada': '--',
                'salida_comer': '--',
                'regreso_comer': '--',
                'salida': '--',
                'gps': '--',
                'dispositivo': '--',
                'ip': '--',
                'horas_netas': '0h 00m',
                'horas_ord': '0h 00m',
                'horas_ext': '0h 00m',
            })

        cursor += timedelta(days=1)

    solicitudes_aprobadas = list(
        SolicitudCambioAsistencia.objects.filter(
            empresa=empresa_actual,
            empleado=empleado,
            estado='aprobada',
            fecha_destino__gte=f_ini,
            fecha_destino__lte=fecha_fin,
        ).order_by('fecha_destino', 'id')
    ) if f_ini <= fecha_fin else []

    return {
        'empresa': empresa_actual,
        'empleado': empleado,
        'turno_emp': turno_emp,
        'fecha_inicio': f_ini,
        'fecha_fin': fecha_fin,
        'filas_stps': filas_stps,
        'solicitudes_aprobadas': solicitudes_aprobadas,
        'resumen': {
            'dias_laborados': dias_laborados,
            'dias_descanso': dias_descanso,
            'dias_ausencia': dias_ausencia,
            'dias_falta': dias_falta,
            'total_netas': _formatear_duracion(timedelta(seconds=total_segundos)) if total_segundos else '0h 00m',
            'total_ordinarias': _fmt_horas_jornada(total_ord_sec),
            'total_extras': _fmt_horas_jornada(total_ext_sec),
        },
        'generado_en': timezone.localtime(),
    }


def _generar_docx_acuse_stps(ctx):
    """Genera los bytes de un documento Word (.docx) con el Acuse de Jornada STPS para un trabajador."""
    from docx import Document
    from docx.enum.table import WD_TABLE_ALIGNMENT
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Inches, Pt, RGBColor

    def _set_cell_bg(cell, hex_color):
        tcPr = cell._tc.get_or_add_tcPr()
        shd = OxmlElement('w:shd')
        shd.set(qn('w:val'), 'clear')
        shd.set(qn('w:color'), 'auto')
        shd.set(qn('w:fill'), hex_color)
        tcPr.append(shd)

    doc = Document()
    for sec in doc.sections:
        sec.top_margin = Inches(0.55)
        sec.bottom_margin = Inches(0.55)
        sec.left_margin = Inches(0.55)
        sec.right_margin = Inches(0.55)

    empresa = ctx['empresa']
    empleado = ctx['empleado']
    turno_emp = ctx['turno_emp']
    resumen = ctx['resumen']
    nombre_emp = f"{empleado.nombre} {empleado.apellido_paterno} {empleado.apellido_materno or ''}".strip()

    p_tit = doc.add_paragraph()
    p_tit.paragraph_format.space_after = Pt(2)
    r_tit = p_tit.add_run("EXPEDIENTE Y ACUSE DE REGISTRO DE JORNADA LABORAL")
    r_tit.bold = True
    r_tit.font.size = Pt(13)
    r_tit.font.color.rgb = RGBColor(0x1A, 0x25, 0x2F)

    p_sub = doc.add_paragraph()
    p_sub.paragraph_format.space_after = Pt(6)
    empresa_rfc = (getattr(empresa, 'rfc', '') or '').strip()
    rfc_seg = f" | RFC: {empresa_rfc}" if empresa_rfc else ""
    r_sub = p_sub.add_run(
        f"{empresa.nombre}{rfc_seg} | "
        f"Periodo: {ctx['fecha_inicio']:%d/%m/%Y} al {ctx['fecha_fin']:%d/%m/%Y}"
    )
    r_sub.font.size = Pt(9)
    r_sub.font.color.rgb = RGBColor(0x47, 0x55, 0x69)

    def _add_section(title_txt):
        p = doc.add_paragraph()
        p.paragraph_format.space_before = Pt(8)
        p.paragraph_format.space_after = Pt(4)
        r = p.add_run(title_txt)
        r.bold = True
        r.font.size = Pt(10)
        r.font.color.rgb = RGBColor(0x00, 0x8B, 0x8C)

    # 1. Datos del trabajador y privacidad
    _add_section("1. DATOS DEL TRABAJADOR Y EVIDENCIA BIOMÉTRICA")
    t_info = doc.add_table(rows=4, cols=2)
    t_info.style = 'Table Grid'
    turno_txt = f"{turno_emp.nombre} ({turno_emp.jornada_diaria_horas}h/día, {turno_emp.jornada_semanal_horas}h/sem)" if turno_emp else "Jornada General"
    consent_txt = (
        f"Aceptado ({empleado.consentimiento_biometrico_version or 'LFPDPPP'}) - "
        f"{timezone.localtime(empleado.consentimiento_biometrico_fecha):%d/%m/%Y %H:%M}"
        if empleado.consentimiento_biometrico_aceptado and empleado.consentimiento_biometrico_fecha
        else ("Aceptado" if empleado.consentimiento_biometrico_aceptado else "Pendiente")
    )
    info_rows = [
        (f"Nombre: {nombre_emp}", f"No. Empleado: {empleado.num_empleado or '--'}"),
        (f"CURP: {empleado.curp or '--'} | NSS: {empleado.nss or '--'}", f"Puesto / Área: {empleado.puesto or '--'} / {empleado.departamento or '--'}"),
        (f"Fecha Ingreso: {empleado.fecha_ingreso:%d/%m/%Y}" if empleado.fecha_ingreso else "Fecha Ingreso: --", f"Turno: {turno_txt}"),
        (f"Aviso Privacidad Biométrico: {consent_txt}", f"IP / Dispositivo: {empleado.consentimiento_biometrico_ip or '--'} / {empleado.dispositivo_nombre or '--'}"),
    ]
    for idx, (c1, c2) in enumerate(info_rows):
        for col_i, txt in enumerate((c1, c2)):
            cell = t_info.rows[idx].cells[col_i]
            _set_cell_bg(cell, "F8FAFC")
            run = cell.paragraphs[0].add_run(txt)
            run.font.size = Pt(8.5)

    # 2. Resumen consolidado
    _add_section("2. RESUMEN CONSOLIDADO DEL PERIODO")
    t_res = doc.add_table(rows=2, cols=6)
    t_res.style = 'Table Grid'
    res_headers = ["Laborados", "Descansos", "Ausencias", "Faltas", "Horas Netas", "Ord. / Extras"]
    res_vals = [
        str(resumen['dias_laborados']),
        str(resumen['dias_descanso']),
        str(resumen['dias_ausencia']),
        str(resumen['dias_falta']),
        resumen['total_netas'],
        f"{resumen['total_ordinarias']} / {resumen['total_extras']}",
    ]
    for i, h in enumerate(res_headers):
        c = t_res.rows[0].cells[i]
        _set_cell_bg(c, "1A252F")
        p = c.paragraphs[0]
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        r = p.add_run(h)
        r.bold = True
        r.font.size = Pt(8)
        r.font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)

        cv = t_res.rows[1].cells[i]
        pv = cv.paragraphs[0]
        pv.alignment = WD_ALIGN_PARAGRAPH.CENTER
        rv = pv.add_run(res_vals[i])
        rv.bold = True
        rv.font.size = Pt(8.5)

    # 3. Bitácora diaria
    _add_section("3. BITÁCORA DIARIA DE ASISTENCIAS Y TIEMPOS")
    headers_dia = ["Fecha", "Estatus", "Entrada", "Sal. Comer", "Reg. Comer", "Salida", "Netas", "Ord.", "Ext."]
    t_dia = doc.add_table(rows=1, cols=len(headers_dia))
    t_dia.style = 'Table Grid'
    t_dia.alignment = WD_TABLE_ALIGNMENT.CENTER
    for i, h in enumerate(headers_dia):
        c = t_dia.rows[0].cells[i]
        _set_cell_bg(c, "00B8B9")
        p = c.paragraphs[0]
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        r = p.add_run(h)
        r.bold = True
        r.font.size = Pt(7.5)
        r.font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)

    for f in ctx['filas_stps']:
        row_cells = t_dia.add_row().cells
        vals = [
            f['fecha'].strftime('%d/%m/%Y'),
            f['estatus'],
            f['entrada'],
            f['salida_comer'],
            f['regreso_comer'],
            f['salida'],
            f['horas_netas'],
            f['horas_ord'],
            f['horas_ext'],
        ]
        bg = "F1F5F9" if f['tipo_fila'] in ('ausencia', 'descanso') else ("FFF5F5" if f['tipo_fila'] == 'falta' else None)
        for i, val in enumerate(vals):
            if bg:
                _set_cell_bg(row_cells[i], bg)
            p = row_cells[i].paragraphs[0]
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            r = p.add_run(val)
            r.font.size = Pt(7.5)
            if f['tipo_fila'] in ('ausencia', 'descanso'):
                r.italic = True
                r.font.color.rgb = RGBColor(0x64, 0x74, 0x8B)
            elif f['tipo_fila'] == 'falta':
                r.font.color.rgb = RGBColor(0xC9, 0x2A, 0x2A)

    # 4. Modificaciones aprobadas
    if ctx['solicitudes_aprobadas']:
        _add_section("4. BITÁCORA DE MODIFICACIONES / ALTAS APROBADAS")
        t_sol = doc.add_table(rows=1, cols=5)
        t_sol.style = 'Table Grid'
        for i, h in enumerate(["Jornada", "Solicitante", "Aprobación", "Cambios Autorizados", "Firma / Biometría"]):
            c = t_sol.rows[0].cells[i]
            _set_cell_bg(c, "1A252F")
            p = c.paragraphs[0]
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            r = p.add_run(h)
            r.bold = True
            r.font.size = Pt(7.5)
            r.font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)
        for sol in ctx['solicitudes_aprobadas']:
            rc = t_sol.add_row().cells
            cambios_txt = "\n".join(
                f"{ch.get('campo', '')}: {ch.get('antes') or 'Sin registro'} -> {ch.get('despues') or 'Sin registro'}"
                for ch in (sol.resumen_cambios or [])
            ) or "--"
            if sol.notas_observaciones:
                cambios_txt += f"\nNota: {sol.notas_observaciones}"
            resp_txt = timezone.localtime(sol.respondido_en).strftime('%d/%m/%Y %H:%M') if sol.respondido_en else '--'
            bio_txt = f"Facial OK ({sol.similitud_facial:.0f}%)" if sol.verificacion_facial_aprobada and sol.similitud_facial else ("Facial OK" if sol.verificacion_facial_aprobada else "Electrónica")
            for i, val in enumerate([sol.fecha_destino.strftime('%d/%m/%Y'), sol.solicitante_nombre or 'RH', resp_txt, cambios_txt, bio_txt]):
                r = rc[i].paragraphs[0].add_run(val)
                r.font.size = Pt(7.5)
            if sol.firma_colaborador:
                try:
                    p_img = rc[4].add_paragraph()
                    p_img.alignment = WD_ALIGN_PARAGRAPH.CENTER
                    p_img.add_run().add_picture(sol.firma_colaborador.path, width=Inches(1.0))
                except Exception:
                    pass

    # 5. Firmas
    p_conf = doc.add_paragraph()
    p_conf.paragraph_format.space_before = Pt(10)
    p_conf.paragraph_format.space_after = Pt(18)
    r_conf = p_conf.add_run(
        f"Manifestación de Conformidad: El trabajador {nombre_emp} manifiesta haber revisado el presente registro "
        f"de jornada del {ctx['fecha_inicio']:%d/%m/%Y} al {ctx['fecha_fin']:%d/%m/%Y}, reconociendo la veracidad de los "
        "registros asentados."
    )
    r_conf.font.size = Pt(8)

    t_sig = doc.add_table(rows=1, cols=2)
    t_sig.alignment = WD_TABLE_ALIGNMENT.CENTER
    p1 = t_sig.rows[0].cells[0].paragraphs[0]
    p1.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p1.add_run(f"\n______________________________\n{nombre_emp}\nFirma de Conformidad del Trabajador").font.size = Pt(8.5)
    p2 = t_sig.rows[0].cells[1].paragraphs[0]
    p2.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p2.add_run(f"\n______________________________\n{empresa.nombre}\nRecursos Humanos / Representante Patronal").font.size = Pt(8.5)

    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()


@login_required(login_url='/login/')
@_require_any_hr_permission([
    ('empleados', 'acuse_stps'),
    ('asistencias', 'acuse_stps'),
])
def acuse_jornada_stps(request, id):
    """Expediente y Acuse de Registro de Jornada para Inspección STPS (Art. 804 LFT)."""
    empresa_actual = get_empresa_actual(request)
    empleado = get_object_or_404(
        Empleado.objects.select_related('sucursal', 'contratista', 'tipo_turno'),
        id=id,
        empresa=empresa_actual,
    )
    fecha_inicio, fecha_fin = _parsear_rango_fechas(request)
    ctx = _construir_contexto_acuse_stps(empresa_actual, empleado, fecha_inicio, fecha_fin)
    return render(request, 'recursos_humanos/acuse_jornada_stps.html', ctx)


def _generar_pdf_acuse_stps(ctx):
    """Genera un PDF con esquinas redondeadas vectoriales (ReportLab) idéntico al Acuse STPS individual."""
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import (
        Flowable,
        Image as RLImage,
        Paragraph,
        SimpleDocTemplate,
        Spacer,
        Table,
        TableStyle,
    )

    class RoundedBox(Flowable):
        def __init__(self, inner, width, bg_color="#F8FAFC", border_color="#CBD5E1", radius=6, pad=7):
            super().__init__()
            self.inner = inner
            self.box_width = width
            self.bg_color = colors.HexColor(bg_color)
            self.border_color = colors.HexColor(border_color)
            self.radius = radius
            self.pad = pad
            self._inner_w = max(10, width - 2 * pad)
            _, ih = self.inner.wrap(self._inner_w, 10000)
            self.box_height = ih + 2 * pad
            self.width = width
            self.height = self.box_height

        def wrap(self, availWidth, availHeight):
            _, ih = self.inner.wrap(self._inner_w, availHeight)
            self.box_height = ih + 2 * self.pad
            self.height = self.box_height
            return self.box_width, self.box_height

        def draw(self):
            c = self.canv
            c.saveState()
            c.setFillColor(self.bg_color)
            c.setStrokeColor(self.border_color)
            c.setLineWidth(0.75)
            c.roundRect(0, 0, self.box_width, self.box_height, self.radius, stroke=1, fill=1)
            c.restoreState()
            self.inner.drawOn(c, self.pad, self.pad)

    class SectionTitleBar(Flowable):
        def __init__(self, text, width):
            super().__init__()
            self.text = text
            self.width = width
            self.height = 14

        def wrap(self, availWidth, availHeight):
            return self.width, self.height

        def draw(self):
            c = self.canv
            c.saveState()
            c.setFillColor(colors.HexColor("#00B8B9"))
            c.rect(0, 2, 2.8, 10, stroke=0, fill=1)
            c.setFillColor(colors.HexColor("#1A252F"))
            c.setFont("Helvetica-Bold", 8.2)
            c.drawString(7, 4, self.text.upper())
            c.restoreState()

    class NumberedCanvasMixin:
        pass

    from reportlab.pdfgen import canvas as rl_canvas

    class NumberedCanvas(rl_canvas.Canvas):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self._saved_page_states = []

        def showPage(self):
            self._saved_page_states.append(dict(self.__dict__))
            self._startPage()

        def save(self):
            num_pages = len(self._saved_page_states)
            for state in self._saved_page_states:
                self.__dict__.update(state)
                self._draw_page_number(num_pages)
                super().showPage()
            super().save()

        def _draw_page_number(self, page_count):
            self.saveState()
            self.setFont("Helvetica", 7.5)
            self.setFillColor(colors.HexColor("#64748B"))
            self.drawRightString(letter[0] - 12 * mm, 8 * mm, f"Hoja {self._pageNumber} de {page_count}")
            self.restoreState()

    buf = BytesIO()
    margin_lr = 12 * mm
    doc = SimpleDocTemplate(
        buf,
        pagesize=letter,
        leftMargin=margin_lr,
        rightMargin=margin_lr,
        topMargin=11 * mm,
        bottomMargin=14 * mm,
    )
    content_w = letter[0] - 2 * margin_lr

    empresa = ctx['empresa']
    empleado = ctx['empleado']
    turno_emp = ctx['turno_emp']
    resumen = ctx['resumen']
    nombre_emp = f"{empleado.nombre} {empleado.apellido_paterno} {empleado.apellido_materno or ''}".strip()

    st_title = ParagraphStyle('stTitle', fontName='Helvetica-Bold', fontSize=11.5, leading=14, textColor=colors.HexColor('#1A252F'))
    st_sub = ParagraphStyle('stSub', fontName='Helvetica', fontSize=8, leading=10.5, textColor=colors.HexColor('#64748B'))
    st_emp = ParagraphStyle('stEmp', fontName='Helvetica-Bold', fontSize=9.5, leading=12, textColor=colors.HexColor('#0F172A'))
    st_body = ParagraphStyle('stBody', fontName='Helvetica', fontSize=7.8, leading=10.5, textColor=colors.HexColor('#1E293B'))
    st_body_sm = ParagraphStyle('stBodySm', fontName='Helvetica', fontSize=7.5, leading=10, textColor=colors.HexColor('#1E293B'))
    st_right = ParagraphStyle('stRight', fontName='Helvetica', fontSize=7.5, leading=10, alignment=TA_RIGHT, textColor=colors.HexColor('#64748B'))
    st_badge = ParagraphStyle('stBadge', fontName='Helvetica-Bold', fontSize=8, leading=10, alignment=TA_CENTER, textColor=colors.HexColor('#008B8C'))
    st_kpi_lbl = ParagraphStyle('stKpiLbl', fontName='Helvetica', fontSize=6.5, leading=8, alignment=TA_CENTER, textColor=colors.HexColor('#64748B'))
    st_th = ParagraphStyle('stTh', fontName='Helvetica-Bold', fontSize=7.5, leading=9, alignment=TA_CENTER, textColor=colors.white)
    st_td = ParagraphStyle('stTd', fontName='Helvetica', fontSize=7.3, leading=9.5, alignment=TA_CENTER, textColor=colors.HexColor('#1E293B'))
    st_td_bold = ParagraphStyle('stTdB', fontName='Helvetica-Bold', fontSize=7.3, leading=9.5, alignment=TA_CENTER, textColor=colors.HexColor('#1E293B'))
    st_td_aus = ParagraphStyle('stTdA', fontName='Helvetica-Oblique', fontSize=7.3, leading=9.5, alignment=TA_CENTER, textColor=colors.HexColor('#64748B'))
    st_td_falta = ParagraphStyle('stTdF', fontName='Helvetica-Bold', fontSize=7.3, leading=9.5, alignment=TA_CENTER, textColor=colors.HexColor('#C92A2A'))
    st_sig = ParagraphStyle('stSig', fontName='Helvetica', fontSize=7.8, leading=10, alignment=TA_CENTER, textColor=colors.HexColor('#1E293B'))

    story = []

    # Encabezado
    dir_parts = [p for p in [
        getattr(empresa, 'calle', ''),
        f"#{getattr(empresa, 'numero', '')}" if getattr(empresa, 'numero', '') else '',
        getattr(empresa, 'colonia', ''),
        getattr(empresa, 'estado', ''),
    ] if str(p or '').strip()]
    dir_txt = ', '.join(str(p).strip() for p in dir_parts)

    left_hdr = Table([
        [Paragraph("EXPEDIENTE Y ACUSE DE REGISTRO DE JORNADA LABORAL", st_title)],
        [Paragraph("Control de Asistencia, Horas Ordinarias, Tiempo Extraordinario y Auditoría (Art. 804 LFT)", st_sub)],
        [Spacer(1, 3)],
        [Paragraph(empresa.nombre or "", st_emp)],
        [Paragraph(dir_txt, st_sub)] if dir_txt else [Spacer(1, 1)],
    ], colWidths=[content_w * 0.68])
    left_hdr.setStyle(TableStyle([('LEFTPADDING', (0, 0), (-1, -1), 0), ('RIGHTPADDING', (0, 0), (-1, -1), 0), ('TOPPADDING', (0, 0), (-1, -1), 0), ('BOTTOMPADDING', (0, 0), (-1, -1), 1)]))

    pill = RoundedBox(
        Paragraph(f"Periodo: {ctx['fecha_inicio']:%d/%m/%Y} al {ctx['fecha_fin']:%d/%m/%Y}", st_badge),
        width=content_w * 0.30,
        bg_color="#E6F7F8",
        border_color="#B8ECEC",
        radius=9,
        pad=5,
    )
    right_hdr = Table([
        [pill],
        [Spacer(1, 4)],
        [Paragraph(f"Generado el: {ctx['generado_en']:%d/%m/%Y %H:%M}", st_right)],
    ], colWidths=[content_w * 0.30])
    right_hdr.setStyle(TableStyle([('ALIGN', (0, 0), (-1, -1), 'RIGHT'), ('LEFTPADDING', (0, 0), (-1, -1), 0), ('RIGHTPADDING', (0, 0), (-1, -1), 0), ('TOPPADDING', (0, 0), (-1, -1), 0), ('BOTTOMPADDING', (0, 0), (-1, -1), 0)]))

    hdr_tbl = Table([[left_hdr, right_hdr]], colWidths=[content_w * 0.70, content_w * 0.30])
    hdr_tbl.setStyle(TableStyle([
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('LINEBELOW', (0, 0), (-1, -1), 2.2, colors.HexColor('#00B8B9')),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 8),
        ('LEFTPADDING', (0, 0), (-1, -1), 0),
        ('RIGHTPADDING', (0, 0), (-1, -1), 0),
    ]))
    story.append(hdr_tbl)
    story.append(Spacer(1, 10))

    # 1 y 2. Datos del trabajador y evidencia biométrica (con esquinas redondeadas)
    w1 = content_w * 0.56
    w2 = content_w * 0.41
    gap_w = content_w - w1 - w2

    turno_txt = f"{turno_emp.nombre} ({turno_emp.jornada_diaria_horas}h diarias / {turno_emp.jornada_semanal_horas}h semanales)" if turno_emp else "Jornada General de Empresa"
    f_ing_txt = empleado.fecha_ingreso.strftime('%d/%m/%Y') if empleado.fecha_ingreso else '--'
    inner1 = Table([
        [Paragraph(f"<b>Nombre:</b> {nombre_emp}", st_body), Paragraph(f"<b>No. Empleado:</b> {empleado.num_empleado or '--'}", st_body)],
        [Paragraph(f"<b>CURP:</b> {empleado.curp or '--'}", st_body), Paragraph(f"<b>NSS:</b> {empleado.nss or '--'}", st_body)],
        [Paragraph(f"<b>Puesto / Área:</b> {empleado.puesto or '--'} / {empleado.departamento or '--'}", st_body), Paragraph(f"<b>Fecha de Ingreso:</b> {f_ing_txt}", st_body)],
        [Paragraph(f"<b>Turno:</b> {turno_txt}", st_body), ""],
    ], colWidths=[(w1 - 14) * 0.56, (w1 - 14) * 0.44])
    inner1.setStyle(TableStyle([
        ('SPAN', (0, 3), (1, 3)),
        ('LEFTPADDING', (0, 0), (-1, -1), 0),
        ('RIGHTPADDING', (0, 0), (-1, -1), 2),
        ('TOPPADDING', (0, 0), (-1, -1), 1.5),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 1.5),
    ]))
    box1 = RoundedBox(inner1, width=w1, bg_color="#F8FAFC", border_color="#CBD5E1", radius=6, pad=7)

    consent_txt = (
        f'<font color="#2F9E44"><b>Aceptado ({empleado.consentimiento_biometrico_version or "LFPDPPP"})</b></font>'
        if empleado.consentimiento_biometrico_aceptado
        else '<font color="#F08C00"><b>Pendiente</b></font>'
    )
    f_ac_txt = timezone.localtime(empleado.consentimiento_biometrico_fecha).strftime('%d/%m/%Y %H:%M') if empleado.consentimiento_biometrico_fecha else '--'
    inner2 = Table([
        [Paragraph(f"<b>Aviso de Privacidad Biométrico:</b> {consent_txt}", st_body)],
        [Paragraph(f"<b>Fecha Aceptación:</b> {f_ac_txt}", st_body)],
        [Paragraph(f"<b>IP Aceptación:</b> {empleado.consentimiento_biometrico_ip or '--'}", st_body)],
        [Paragraph(f"<b>Dispositivo Vinculado:</b> {empleado.dispositivo_nombre or '--'}", st_body)],
    ], colWidths=[w2 - 14])
    inner2.setStyle(TableStyle([
        ('LEFTPADDING', (0, 0), (-1, -1), 0),
        ('RIGHTPADDING', (0, 0), (-1, -1), 0),
        ('TOPPADDING', (0, 0), (-1, -1), 1.5),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 1.5),
    ]))
    box2 = RoundedBox(inner2, width=w2, bg_color="#F8FAFC", border_color="#CBD5E1", radius=6, pad=7)

    top_boxes = Table([
        [SectionTitleBar("1. Datos del Trabajador y Jornada Asignada", w1), "", SectionTitleBar("2. Evidencia Biométrica y Privacidad", w2)],
        [box1, "", box2],
    ], colWidths=[w1, gap_w, w2])
    top_boxes.setStyle(TableStyle([
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('LEFTPADDING', (0, 0), (-1, -1), 0),
        ('RIGHTPADDING', (0, 0), (-1, -1), 0),
        ('TOPPADDING', (0, 0), (-1, -1), 0),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 3),
    ]))
    story.append(top_boxes)
    story.append(Spacer(1, 10))

    # 3. Resumen consolidado (6 tarjetas redondeadas)
    story.append(SectionTitleBar("3. Resumen Consolidado del Periodo", content_w))
    story.append(Spacer(1, 3))
    kpi_specs = [
        ("DÍAS LABORADOS", str(resumen['dias_laborados']), "#1E293B", 0.155),
        ("DESCANSOS", str(resumen['dias_descanso']), "#64748B", 0.145),
        ("AUSENCIAS", str(resumen['dias_ausencia']), "#008B8C", 0.145),
        ("FALTAS", str(resumen['dias_falta']), "#E03131", 0.145),
        ("HORAS NETAS", resumen['total_netas'], "#1E293B", 0.165),
        ("ORDINARIAS / EXTRAS", f"{resumen['total_ordinarias']} / {resumen['total_extras']}", "#1E293B", 0.245),
    ]
    kpi_gap = 4.5
    avail_kpi_w = content_w - kpi_gap * (len(kpi_specs) - 1)
    kpi_row = []
    kpi_col_widths = []
    for idx, (lbl, val, col_hex, ratio) in enumerate(kpi_specs):
        kw = avail_kpi_w * ratio
        st_v = ParagraphStyle(f'kv{idx}', fontName='Helvetica-Bold', fontSize=10.5, leading=13, alignment=TA_CENTER, textColor=colors.HexColor(col_hex))
        inner_k = Table([[Paragraph(lbl, st_kpi_lbl)], [Paragraph(val, st_v)]], colWidths=[kw - 10])
        inner_k.setStyle(TableStyle([('LEFTPADDING', (0, 0), (-1, -1), 0), ('RIGHTPADDING', (0, 0), (-1, -1), 0), ('TOPPADDING', (0, 0), (-1, -1), 1), ('BOTTOMPADDING', (0, 0), (-1, -1), 1)]))
        kpi_row.append(RoundedBox(inner_k, width=kw, bg_color="#F8FAFC", border_color="#CBD5E1", radius=6, pad=5))
        kpi_col_widths.append(kw)
        if idx < len(kpi_specs) - 1:
            kpi_row.append("")
            kpi_col_widths.append(kpi_gap)

    kpi_tbl = Table([kpi_row], colWidths=kpi_col_widths)
    kpi_tbl.setStyle(TableStyle([('VALIGN', (0, 0), (-1, -1), 'MIDDLE'), ('LEFTPADDING', (0, 0), (-1, -1), 0), ('RIGHTPADDING', (0, 0), (-1, -1), 0), ('TOPPADDING', (0, 0), (-1, -1), 0), ('BOTTOMPADDING', (0, 0), (-1, -1), 0)]))
    story.append(kpi_tbl)
    story.append(Spacer(1, 10))

    # 4. Bitácora diaria
    story.append(SectionTitleBar("4. Bitácora Diaria de Asistencias y Tiempos", content_w))
    story.append(Spacer(1, 3))
    dia_widths = [content_w * r for r in (0.11, 0.15, 0.11, 0.11, 0.11, 0.11, 0.10, 0.10, 0.10)]
    dia_rows = [[Paragraph(h, st_th) for h in ["Fecha", "Estatus", "Entrada", "Sal. Comer", "Reg. Comer", "Salida", "Netas", "Ordinarias", "Extras"]]]
    dia_styles = [
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#1A252F')),
        ('GRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#CBD5E1')),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('TOPPADDING', (0, 0), (-1, -1), 4.5),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 4.5),
        ('LEFTPADDING', (0, 0), (-1, -1), 3),
        ('RIGHTPADDING', (0, 0), (-1, -1), 3),
    ]
    for r_i, f in enumerate(ctx['filas_stps'], start=1):
        es_aus = f['tipo_fila'] in ('ausencia', 'descanso')
        es_falta = f['tipo_fila'] == 'falta'
        st_use = st_td_aus if es_aus else (st_td_falta if es_falta else st_td)
        st_est = st_td_aus if es_aus else (st_td_falta if es_falta else st_td_bold)
        dia_rows.append([
            Paragraph(f['fecha'].strftime('%d/%m/%Y'), st_use),
            Paragraph(f['estatus'], st_est),
            Paragraph(f['entrada'], st_use),
            Paragraph(f['salida_comer'], st_use),
            Paragraph(f['regreso_comer'], st_use),
            Paragraph(f['salida'], st_use),
            Paragraph(f['horas_netas'], st_est),
            Paragraph(f['horas_ord'], st_use),
            Paragraph(f['horas_ext'], st_use),
        ])
        if es_aus:
            dia_styles.append(('BACKGROUND', (0, r_i), (-1, r_i), colors.HexColor('#F8FAFC')))
        elif es_falta:
            dia_styles.append(('BACKGROUND', (0, r_i), (-1, r_i), colors.HexColor('#FFF5F5')))

    t_dia = Table(dia_rows, colWidths=dia_widths, repeatRows=1)
    t_dia.setStyle(TableStyle(dia_styles))
    story.append(t_dia)
    story.append(Spacer(1, 10))

    # 5. Bitácora de modificaciones aprobadas
    if ctx['solicitudes_aprobadas']:
        story.append(SectionTitleBar("5. Bitácora de Modificaciones / Altas Aprobadas con Firma del Trabajador", content_w))
        story.append(Spacer(1, 3))
        sol_widths = [content_w * r for r in (0.11, 0.14, 0.15, 0.32, 0.13, 0.15)]
        sol_rows = [[Paragraph(h, st_th) for h in ["Jornada", "Solicitante", "Fecha Aprobación", "Cambios Autorizados", "Validación Facial", "Firma"]]]
        for sol in ctx['solicitudes_aprobadas']:
            cambios_html = "<br/>".join(
                f"<b>{ch.get('campo', '')}:</b> {ch.get('antes') or 'Sin registro'} &rarr; {ch.get('despues') or 'Sin registro'}"
                for ch in (sol.resumen_cambios or [])
            ) or "--"
            if sol.notas_observaciones:
                cambios_html += f"<br/><i>Nota: {sol.notas_observaciones}</i>"
            resp_txt = timezone.localtime(sol.respondido_en).strftime('%d/%m/%Y %H:%M') if sol.respondido_en else '--'
            bio_html = (
                f'<font color="#2F9E44"><b>Verificada ({sol.similitud_facial:.0f}%)</b></font>'
                if sol.verificacion_facial_aprobada and sol.similitud_facial
                else ('<font color="#2F9E44"><b>Verificada</b></font>' if sol.verificacion_facial_aprobada else '--')
            )
            firma_cell = Paragraph("Aprobación electrónica", st_td)
            if sol.firma_colaborador:
                try:
                    firma_cell = RLImage(sol.firma_colaborador.path, width=26 * mm, height=11 * mm, kind='proportional')
                except Exception:
                    pass
            sol_rows.append([
                Paragraph(sol.fecha_destino.strftime('%d/%m/%Y'), st_td),
                Paragraph(sol.solicitante_nombre or 'RH', st_td),
                Paragraph(resp_txt, st_td),
                Paragraph(cambios_html, ParagraphStyle('stCh', fontName='Helvetica', fontSize=7, leading=9.5, alignment=TA_LEFT, textColor=colors.HexColor('#1E293B'))),
                Paragraph(bio_html, st_td),
                firma_cell,
            ])
        t_sol = Table(sol_rows, colWidths=sol_widths, repeatRows=1)
        t_sol.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#1A252F')),
            ('GRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#CBD5E1')),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('ALIGN', (5, 1), (5, -1), 'CENTER'),
            ('TOPPADDING', (0, 0), (-1, -1), 4.5),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 4.5),
        ]))
        story.append(t_sol)
        story.append(Spacer(1, 10))

    # 6. Manifestación de conformidad y firmas (con esquinas redondeadas)
    sig_inner = Table([
        [Paragraph(
            f"<b>Manifestación de Conformidad:</b> El trabajador manifiesta haber revisado el presente registro de asistencia "
            f"y jornada laboral correspondiente al periodo del <b>{ctx['fecha_inicio']:%d/%m/%Y}</b> al "
            f"<b>{ctx['fecha_fin']:%d/%m/%Y}</b>, reconociendo la veracidad de sus entradas, salidas, pausas de comida, "
            f"ausencias y horas laboradas asentadas.",
            st_body_sm,
        ), ""],
        [Spacer(1, 26), Spacer(1, 26)],
        [
            Table([[Paragraph(f"<b>{nombre_emp}</b><br/><font color='#64748B'>Nombre y Firma de Conformidad del Trabajador</font>", st_sig)]], colWidths=[(content_w - 40) * 0.45]),
            Table([[Paragraph(f"<b>{empresa.nombre or ''}</b><br/><font color='#64748B'>Recursos Humanos / Representante Patronal</font>", st_sig)]], colWidths=[(content_w - 40) * 0.45]),
        ],
    ], colWidths=[(content_w - 16) * 0.5, (content_w - 16) * 0.5])
    sig_inner.setStyle(TableStyle([
        ('SPAN', (0, 0), (1, 0)),
        ('ALIGN', (0, 2), (1, 2), 'CENTER'),
        ('LINEABOVE', (0, 2), (0, 2), 0.75, colors.HexColor('#334155')),
        ('LINEABOVE', (1, 2), (1, 2), 0.75, colors.HexColor('#334155')),
        ('TOPPADDING', (0, 2), (1, 2), 4),
        ('LEFTPADDING', (0, 0), (-1, -1), 6),
        ('RIGHTPADDING', (0, 0), (-1, -1), 6),
    ]))
    story.append(RoundedBox(sig_inner, width=content_w, bg_color="#F8FAFC", border_color="#CBD5E1", radius=6, pad=8))

    doc.build(story, canvasmaker=NumberedCanvas)
    return buf.getvalue()


def _encontrar_navegador_headless():
    """Localiza Chrome/Edge/Chromium para renderizar HTML a PDF idéntico a Imprimir / Guardar PDF."""
    import os
    import shutil
    for nombre in ('google-chrome', 'chromium', 'chromium-browser', 'chrome', 'msedge'):
        ruta = shutil.which(nombre)
        if ruta:
            return ruta
    rutas_comunes = [
        r'C:\Program Files\Google\Chrome\Application\chrome.exe',
        r'C:\Program Files (x86)\Google\Chrome\Application\chrome.exe',
        r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe',
        r'C:\Program Files\Microsoft\Edge\Application\msedge.exe',
        '/usr/bin/google-chrome',
        '/usr/bin/chromium',
        '/usr/bin/chromium-browser',
    ]
    for ruta in rutas_comunes:
        if os.path.exists(ruta):
            return ruta
    return None


def _html_a_pdf_chromium(html_str, browser_path=None):
    """Convierte HTML a PDF usando Chrome/Edge headless con el diseño exacto de acuse_jornada_stps.html."""
    import subprocess
    import tempfile
    from pathlib import Path

    if not browser_path:
        browser_path = _encontrar_navegador_headless()
    if not browser_path:
        return None

    with tempfile.TemporaryDirectory() as tmpdir:
        html_path = Path(tmpdir) / 'acuse.html'
        pdf_path = Path(tmpdir) / 'acuse.pdf'
        html_path.write_text(html_str, encoding='utf-8')
        cmd = [
            browser_path,
            '--headless',
            '--disable-gpu',
            '--no-sandbox',
            '--disable-dev-shm-usage',
            '--no-pdf-header-footer',
            f'--print-to-pdf={pdf_path}',
            html_path.as_uri(),
        ]
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
        if res.returncode == 0 and pdf_path.exists() and pdf_path.stat().st_size > 0:
            return pdf_path.read_bytes()
    return None


@login_required(login_url='/login/')
@require_hr_permission('asistencias', 'acuse_stps')
def exportar_acuse_stps_contratista_zip(request):
    """Genera 1 documento PDF de Acuse STPS por cada trabajador del contratista/periodo y los descarga en ZIP."""
    import re as _re
    import zipfile
    from django.db.models import Q
    from django.template.loader import render_to_string

    empresa_actual = get_empresa_actual(request)
    fecha_inicio, fecha_fin = _parsear_rango_fechas(request)
    contratista_id = (request.GET.get('contratista_id') or '').strip()

    empleados_qs = Empleado.objects.filter(
        empresa=empresa_actual,
        estado__in=_ESTADOS_REPORTE_PERMITIDOS,
    ).select_related('sucursal', 'contratista', 'tipo_turno').order_by('nombre', 'apellido_paterno', 'apellido_materno')

    etiqueta_ct = 'Todos_Contratistas'
    if contratista_id and contratista_id != 'todos':
        contratista_obj = get_object_or_404(Contratista, id=contratista_id, empresa=empresa_actual)
        empleados_qs = empleados_qs.filter(contratista=contratista_obj)
        etiqueta_ct = _re.sub(r'[^A-Za-z0-9_-]+', '_', contratista_obj.nombre_razon_social).strip('_') or 'Contratista'

    # Filtrar empleados que ya estaban laborando en el periodo consultado (según fecha_ingreso / antigüedad)
    empleados_qs = empleados_qs.filter(
        Q(fecha_ingreso__isnull=True, fecha_antiguedad__isnull=True)
        | Q(fecha_ingreso__lte=fecha_fin)
        | Q(fecha_ingreso__isnull=True, fecha_antiguedad__lte=fecha_fin)
    )

    empleados_list = list(empleados_qs)
    if not empleados_list:
        messages.warning(request, 'No se encontraron empleados vigentes para el contratista y periodo seleccionados.')
        return redirect('lista_asistencias_dia')

    browser_path = _encontrar_navegador_headless()
    try:
        import reportlab  # noqa: F401
        usar_reportlab = True
    except ImportError:
        usar_reportlab = False

    zip_buffer = BytesIO()
    with zipfile.ZipFile(zip_buffer, 'w', zipfile.ZIP_DEFLATED) as zf:
        for emp in empleados_list:
            ctx = _construir_contexto_acuse_stps(empresa_actual, emp, fecha_inicio, fecha_fin)
            ctx['es_pdf_zip'] = True
            for sol in ctx['solicitudes_aprobadas']:
                sol.firma_data_uri = ''
                if sol.firma_colaborador:
                    try:
                        with open(sol.firma_colaborador.path, 'rb') as f_sig:
                            b64 = base64.b64encode(f_sig.read()).decode('ascii')
                            sol.firma_data_uri = f'data:image/png;base64,{b64}'
                    except Exception:
                        pass

            nombre_limpio = _re.sub(
                r'[^A-Za-z0-9_-]+',
                '_',
                f"{emp.num_empleado or emp.id}_{emp.nombre}_{emp.apellido_paterno}".strip()
            ).strip('_')

            html_str = render_to_string('recursos_humanos/acuse_jornada_stps.html', ctx, request=request)
            pdf_bytes = _html_a_pdf_chromium(html_str, browser_path=browser_path) if browser_path else None
            if pdf_bytes:
                zf.writestr(f"Acuse_STPS_{nombre_limpio}.pdf", pdf_bytes)
            elif usar_reportlab:
                zf.writestr(f"Acuse_STPS_{nombre_limpio}.pdf", _generar_pdf_acuse_stps(ctx))
            else:
                zf.writestr(f"Acuse_STPS_{nombre_limpio}.html", html_str.encode('utf-8'))

    zip_buffer.seek(0)
    filename = f"Acuses_STPS_{etiqueta_ct}_{fecha_inicio:%Y%m%d}_{fecha_fin:%Y%m%d}.zip"
    resp = HttpResponse(zip_buffer.getvalue(), content_type='application/zip')
    resp['Content-Disposition'] = f'attachment; filename="{filename}"'
    return resp


@login_required(login_url='/login/')
@require_hr_permission('checador', 'ver')
def checador_oficina(request):
    """Modo Kiosco (Checador de Oficina): permite a todos los colaboradores checar por rostro desde una misma sesión."""
    empresa_actual = get_empresa_actual(request)
    hoy = timezone.localdate()

    empleados_kiosco = Empleado.objects.filter(
        empresa=empresa_actual,
        estado='activo',
    ).order_by('nombre', 'apellido_paterno', 'apellido_materno')

    total_rostros = empleados_kiosco.filter(descriptor_facial__isnull=False).count()

    ultimas_checadas = (
        AsistenciaEmpleado.objects.filter(empresa=empresa_actual, fecha=hoy)
        .select_related('empleado')
        .order_by('-fecha_hora')[:10]
    )

    return render(request, 'recursos_humanos/checador_oficina.html', {
        'empresa': empresa_actual,
        'hoy': hoy,
        'total_rostros': total_rostros,
        'empleados_kiosco': empleados_kiosco,
        'aviso_biometrico_version': _AVISO_PRIVACIDAD_BIOMETRICO_VERSION,
        'aviso_biometrico_texto': _construir_aviso_privacidad_biometrico(empresa_actual),
        'ultimas_checadas': ultimas_checadas,
    })


@login_required(login_url='/login/')
@require_POST
@require_hr_permission('checador', 'ver', json_response=True)
def checador_registrar_ajax(request):
    """Identifica al colaborador por su descriptor facial 128-D dentro de la empresa y registra su checada."""
    empresa_actual = get_empresa_actual(request)
    offline_uuid, sinc_offline, ahora, fecha_sinc = _resolver_contexto_offline_request(request)
    if offline_uuid:
        existente = AsistenciaEmpleado.objects.filter(offline_uuid=offline_uuid).select_related('empleado').first()
        if existente:
            return JsonResponse({
                'success': True,
                'duplicate': True,
                'message': 'Checada ya sincronizada previamente.',
            })

    tipo = (request.POST.get('tipo') or '').strip()
    tipos_validos = {k for k, _ in AsistenciaEmpleado.TIPO_REGISTRO_CHOICES}
    if tipo not in tipos_validos:
        return JsonResponse({'success': False, 'error': 'Tipo de movimiento inválido.'}, status=400)

    liveness_ok = (request.POST.get('liveness_verified') or '').strip().lower() in ('1', 'true', 'si', 'yes')
    if not liveness_ok:
        return JsonResponse({
            'success': False,
            'error': 'Debes completar la prueba de vida frente a la cámara para validar tu identidad.'
        }, status=400)

    descriptor_actual = _parsear_descriptor_facial(request.POST.get('face_descriptor'))
    if descriptor_actual is None:
        return JsonResponse({
            'success': False,
            'error': 'No se pudo analizar el rostro correctamente. Colócate de frente con buena iluminación.'
        }, status=400)

    candidatos = Empleado.objects.filter(
        empresa=empresa_actual,
        descriptor_facial__isnull=False,
    ).select_related('sucursal')

    mejor_emp = None
    mejor_dist = None
    mejor_sim = 0.0

    for emp in candidatos:
        desc_ref = _parsear_descriptor_facial(emp.descriptor_facial)
        if not desc_ref:
            continue
        coincide, dist, sim_pct = _comparar_descriptores_faciales(descriptor_actual, desc_ref)
        if coincide and (mejor_dist is None or dist < mejor_dist):
            mejor_emp = emp
            mejor_dist = dist
            mejor_sim = sim_pct

    if mejor_emp is None:
        return JsonResponse({
            'success': False,
            'error': 'Rostro no reconocido. Verifica iluminación y posición, o registra primero el rostro del colaborador.'
        }, status=403)

    nombre_emp = f"{mejor_emp.nombre} {mejor_emp.apellido_paterno} {mejor_emp.apellido_materno or ''}".strip()

    if mejor_emp.estado in ('vacaciones', 'incapacidades', 'permiso'):
        return JsonResponse({
            'success': False,
            'error': f'{nombre_emp}: no es posible checar porque tu estado actual es {mejor_emp.get_estado_display()}.'
        }, status=403)
    if mejor_emp.estado != 'activo':
        return JsonResponse({
            'success': False,
            'error': f'{nombre_emp}: tu perfil de empleado no se encuentra activo.'
        }, status=403)

    hoy_local = timezone.localdate(ahora)
    aus_hoy = AusenciaEmpleado.objects.filter(
        empleado=mejor_emp,
        estado='aprobada',
        fecha_inicio__lte=hoy_local,
        fecha_fin__gte=hoy_local,
    ).first()
    if aus_hoy and not _es_dia_descanso_empleado(empresa_actual, mejor_emp, hoy_local):
        return JsonResponse({
            'success': False,
            'error': f'{nombre_emp}: tienes registrada una ausencia ({aus_hoy.get_tipo_display()}) para hoy.'
        }, status=403)

    fecha_local, registros_hoy = _obtener_jornada_activa(mejor_emp, ahora)
    dia_cerrado = _jornada_del_dia_cerrada(mejor_emp, timezone.localdate(ahora))
    estado_jornada, _, _, acciones_permitidas, _ = _obtener_estado_jornada(registros_hoy, dia_cerrado=dia_cerrado)

    if tipo not in acciones_permitidas:
        if estado_jornada == 'dia_cerrado':
            msg_seq = f'{nombre_emp}: tu jornada de hoy ya fue registrada y cerrada.'
        else:
            msg_seq = f'{nombre_emp}: el movimiento "{_TIPOS_LABELS.get(tipo, tipo)}" no corresponde a tu secuencia actual de hoy.'
        return JsonResponse({'success': False, 'error': msg_seq}, status=400)

    latitud, longitud, gps_err = _parsear_coordenadas(
        request.POST.get('latitud'),
        request.POST.get('longitud'),
    )
    if gps_err:
        latitud = None
        longitud = None

    try:
        precision_gps = float(request.POST.get('precision_gps')) if request.POST.get('precision_gps') else None
    except (TypeError, ValueError):
        precision_gps = None

    registro = AsistenciaEmpleado.objects.create(
        empresa=empresa_actual,
        empleado=mejor_emp,
        sucursal=mejor_emp.sucursal,
        tipo=tipo,
        fecha=fecha_local,
        fecha_hora=ahora,
        latitud=latitud,
        longitud=longitud,
        precision_gps=precision_gps,
        foto=None,
        verificacion_facial=True,
        similitud_facial=mejor_sim,
        prueba_vida_superada=True,
        ip_address=_obtener_ip_cliente(request),
        user_agent=(request.META.get('HTTP_USER_AGENT') or '')[:255],
        dispositivo_nombre='Checador Oficina (Kiosco)',
        offline_uuid=offline_uuid,
        sincronizado_offline=sinc_offline,
        fecha_sincronizacion=fecha_sinc,
    )

    hora_local = timezone.localtime(registro.fecha_hora).strftime('%H:%M:%S')
    return JsonResponse({
        'success': True,
        'empleado_nombre': nombre_emp,
        'num_empleado': mejor_emp.num_empleado or '--',
        'departamento': mejor_emp.departamento or '--',
        'tipo_label': registro.get_tipo_display(),
        'hora': hora_local,
        'similitud': round(mejor_sim, 1),
        'message': f'{nombre_emp} — {registro.get_tipo_display()} registrada a las {hora_local} ({mejor_sim:.0f}% coincidencia).',
    })


@login_required(login_url='/login/')
@require_POST
@require_hr_permission('checador', 'registrar_rostro', json_response=True)
def checador_validar_autorizacion_ajax(request):
    """Valida la contraseña del usuario logueado antes de permitir el registro facial en el Checador Kiosco."""
    password = request.POST.get('password') or ''
    if not password or not request.user.check_password(password):
        return JsonResponse({'success': False, 'error': 'Contraseña incorrecta.'}, status=403)
    return JsonResponse({'success': True})


@login_required(login_url='/login/')
@require_POST
@require_hr_permission('checador', 'registrar_rostro', json_response=True)
def checador_registrar_rostro_ajax(request):
    """Registra el rostro único y consentimiento biométrico de un empleado desde el Checador Kiosco."""
    empresa_actual = get_empresa_actual(request)
    password = request.POST.get('password') or ''
    if not password or not request.user.check_password(password):
        return JsonResponse({'success': False, 'error': 'Contraseña del usuario logueado incorrecta.'}, status=403)

    empleado_id = (request.POST.get('empleado_id') or '').strip()
    if not empleado_id:
        return JsonResponse({'success': False, 'error': 'Selecciona un colaborador.'}, status=400)

    empleado = get_object_or_404(Empleado, id=empleado_id, empresa=empresa_actual)

    consent_ok = (request.POST.get('consentimiento_biometrico_aceptado') or '').strip().lower() in ('1', 'true', 'si', 'yes')
    if not consent_ok:
        return JsonResponse({
            'success': False,
            'error': 'El colaborador debe aceptar el Aviso de Privacidad Biométrico.'
        }, status=400)

    liveness_ok = (request.POST.get('liveness_verified') or '').strip().lower() in ('1', 'true', 'si', 'yes')
    if not liveness_ok:
        return JsonResponse({
            'success': False,
            'error': 'Debes completar la prueba de vida frente a la cámara.'
        }, status=400)

    descriptor_nuevo = _parsear_descriptor_facial(request.POST.get('face_descriptor'))
    if descriptor_nuevo is None:
        return JsonResponse({
            'success': False,
            'error': 'No se pudo capturar el perfil facial. Intenta con buena iluminación.'
        }, status=400)

    foto_file = request.FILES.get('foto')
    if not foto_file:
        return JsonResponse({'success': False, 'error': 'No se recibió la fotografía de referencia.'}, status=400)

    ahora = timezone.now()
    ext = foto_file.name.rsplit('.', 1)[-1].lower() if hasattr(foto_file, 'name') and '.' in foto_file.name else 'jpg'
    nombre_base = f"rostro_emp_{empleado.id}_{timezone.localtime(ahora).strftime('%Y%m%d_%H%M%S')}.{ext}"
    foto_referencia_nueva = _optimizar_foto_asistencia(foto_file, nombre_base)

    if empleado.foto_referencia:
        try:
            empleado.foto_referencia.delete(save=False)
        except Exception:
            pass

    empleado.foto_referencia = foto_referencia_nueva
    empleado.descriptor_facial = descriptor_nuevo
    empleado.rostro_registrado_en = ahora
    empleado.consentimiento_biometrico_aceptado = True
    empleado.consentimiento_biometrico_fecha = ahora
    empleado.consentimiento_biometrico_ip = _obtener_ip_cliente(request)
    empleado.consentimiento_biometrico_user_agent = (request.META.get('HTTP_USER_AGENT') or '')[:255]
    empleado.consentimiento_biometrico_version = _AVISO_PRIVACIDAD_BIOMETRICO_VERSION
    empleado.consentimiento_biometrico_texto = _construir_aviso_privacidad_biometrico(empresa_actual)
    empleado.save(update_fields=[
        'foto_referencia',
        'descriptor_facial',
        'rostro_registrado_en',
        'consentimiento_biometrico_aceptado',
        'consentimiento_biometrico_fecha',
        'consentimiento_biometrico_ip',
        'consentimiento_biometrico_user_agent',
        'consentimiento_biometrico_version',
        'consentimiento_biometrico_texto',
    ])

    total_rostros = Empleado.objects.filter(
        empresa=empresa_actual,
        estado='activo',
        descriptor_facial__isnull=False,
    ).count()
    nombre_emp = f"{empleado.nombre} {empleado.apellido_paterno} {empleado.apellido_materno or ''}".strip()
    return JsonResponse({
        'success': True,
        'total_rostros': total_rostros,
        'message': f'Rostro y consentimiento biométrico registrados correctamente para {nombre_emp}.',
    })


@login_required(login_url='/login/')
@_require_any_hr_permission([('ausencias', 'aprobar'), ('ausencias', 'rechazar')], json_response=True)
@require_POST
def resolver_ausencia_admin_ajax(request, ausencia_id):
    """2ª aprobación (o rechazo) administrativa de una solicitud de ausencia."""
    empresa_actual = get_empresa_actual(request)
    accion = (request.POST.get('accion') or '').strip().lower()
    if accion not in ('aprobar', 'rechazar'):
        return JsonResponse({'success': False, 'error': 'Acción inválida.'}, status=400)

    if not user_has_hr_permission(request, 'ausencias', accion):
        return JsonResponse({'success': False, 'error': 'No tienes permiso para realizar esta acción.'}, status=403)

    ausencia = get_object_or_404(AusenciaEmpleado, id=ausencia_id, empresa=empresa_actual)
    if ausencia.estado in ('aprobada', 'rechazada'):
        return JsonResponse({'success': False, 'error': 'Esta solicitud ya fue resuelta.'}, status=400)

    if accion == 'aprobar':
        if ausencia.estado == 'pendiente_jefe':
            return JsonResponse({
                'success': False,
                'error': 'Falta la 1ª aprobación del jefe inmediato antes de la aprobación administrativa.',
            }, status=400)
        ausencia.estado = 'aprobada'
        ausencia.aprobado_admin_por = request.user
        ausencia.fecha_aprobacion_admin = timezone.now()
        ausencia.save(update_fields=['estado', 'aprobado_admin_por', 'fecha_aprobacion_admin', 'fecha_actualizacion'])
        if ausencia.empleado and ausencia.empleado.usuario_id:
            try:
                from notificaciones.utils import crear_notificacion
                rango_f = (
                    f"{ausencia.fecha_inicio:%d/%m/%Y}"
                    if ausencia.fecha_inicio == ausencia.fecha_fin
                    else f"{ausencia.fecha_inicio:%d/%m/%Y} al {ausencia.fecha_fin:%d/%m/%Y}"
                )
                crear_notificacion(
                    empresa_actual,
                    request.user,
                    f"aprobó tu solicitud de {ausencia.get_tipo_display()} ({rango_f}) por Administración.",
                    link='/recursos-humanos/asistencias/portal/ausencias/',
                    propietario=ausencia.empleado.usuario,
                )
            except Exception:
                pass
        return JsonResponse({'success': True, 'message': 'Ausencia aprobada y circuito cerrado.'})

    motivo = (request.POST.get('motivo') or '').strip()
    ausencia.estado = 'rechazada'
    ausencia.rechazado_por = request.user
    ausencia.fecha_rechazo = timezone.now()
    ausencia.motivo_rechazo = motivo
    ausencia.save(update_fields=['estado', 'rechazado_por', 'fecha_rechazo', 'motivo_rechazo', 'fecha_actualizacion'])
    if ausencia.empleado and ausencia.empleado.usuario_id:
        try:
            from notificaciones.utils import crear_notificacion
            rango_f = (
                f"{ausencia.fecha_inicio:%d/%m/%Y}"
                if ausencia.fecha_inicio == ausencia.fecha_fin
                else f"{ausencia.fecha_inicio:%d/%m/%Y} al {ausencia.fecha_fin:%d/%m/%Y}"
            )
            extra_m = f" Motivo: {motivo}" if motivo else ""
            crear_notificacion(
                empresa_actual,
                request.user,
                f"rechazó tu solicitud de {ausencia.get_tipo_display()} ({rango_f}) por Administración.{extra_m}",
                link='/recursos-humanos/asistencias/portal/ausencias/',
                propietario=ausencia.empleado.usuario,
            )
        except Exception:
            pass
    return JsonResponse({'success': True, 'message': 'Solicitud de ausencia rechazada.'})


@login_required(login_url='/login/')
def portal_ausencias_empleado(request):
    """Módulo Ausencias en el portal del colaborador: historial propio de ausencias."""
    empleado = getattr(request.user, 'empleado', None)
    if not empleado:
        return redirect('dashboard_inicio')

    empresa = empleado.empresa
    mis_ausencias = list(AusenciaEmpleado.objects.filter(
        empresa=empresa,
        empleado=empleado,
    ).select_related('aprobado_jefe_por', 'aprobado_admin_por', 'rechazado_por').order_by('-fecha_inicio', '-id'))
    cfg_pa = ConfiguracionJornadaLaboral.objects.filter(empresa=empresa).first()
    vig_pa_cache = {}
    for aus_item in mis_ausencias:
        aus_item.dias_efectivos = _contar_dias_ausencia_efectivos(
            empresa, empleado, aus_item.fecha_inicio, aus_item.fecha_fin,
            config_jornada=cfg_pa, vigencias_cache=vig_pa_cache,
        )

    return render(request, 'recursos_humanos/portal_ausencias.html', {
        'empresa': empresa,
        'empleado': empleado,
        'hoy': timezone.localdate(),
        'mis_ausencias': mis_ausencias,
        'tipos_ausencia': AusenciaEmpleado.TIPO_CHOICES,
    })


def _format_descripcion_ausencia(aus):
    """Combina serie/folio de incapacidad y descripción separados por ' | ' para reportes."""
    desc = (getattr(aus, 'descripcion', '') or '').strip()
    folio = (getattr(aus, 'serie_folio_incapacidad', '') or '').strip()
    if getattr(aus, 'tipo', '') == 'incapacidades' and folio:
        return f"{folio} | {desc}" if desc else folio
    return desc


def _validar_datos_incapacidad(request, require_file=True):
    """Valida serie/folio (2 letras + 6 números) y archivo PDF/imagen de incapacidad."""
    serie_folio = (request.POST.get('serie_folio_incapacidad') or '').strip().upper()
    if not re.fullmatch(r'[A-Z]{2}[0-9]{6}', serie_folio):
        return '', None, 'La serie y folio de incapacidad debe componerse de 2 letras mayúsculas y 6 números (ej. AB123456).'

    certificado = request.FILES.get('certificado_incapacidad')
    if not certificado:
        if require_file:
            return '', None, 'Debes adjuntar el certificado de incapacidad en formato PDF o fotografía.'
        return serie_folio, None, None

    ext_cert = os.path.splitext(certificado.name or '')[1].lower()
    if ext_cert not in {'.pdf', '.jpg', '.jpeg', '.png', '.webp', '.heic', '.heif'}:
        return '', None, 'El certificado de incapacidad debe ser un archivo PDF o imagen (JPG, PNG, WEBP, HEIC).'
    if certificado.size > 10 * 1024 * 1024:
        return '', None, 'El archivo del certificado de incapacidad no debe superar los 10 MB.'
    return serie_folio, certificado, None


@login_required(login_url='/login/')
@require_POST
def portal_solicitar_ausencia_ajax(request):
    """Permite al colaborador solicitar vacaciones, incapacidades o permiso desde su portal."""
    empleado = getattr(request.user, 'empleado', None)
    if not empleado:
        return JsonResponse({'success': False, 'error': 'Acceso exclusivo para colaboradores.'}, status=403)

    empresa = empleado.empresa
    tipo = (request.POST.get('tipo') or '').strip()
    fecha_inicio_raw = (request.POST.get('fecha_inicio') or '').strip()
    fecha_fin_raw = (request.POST.get('fecha_fin') or '').strip()
    descripcion = (request.POST.get('descripcion') or '').strip()

    tipos_validos = {k for k, _ in AusenciaEmpleado.TIPO_CHOICES}
    if tipo not in tipos_validos:
        return JsonResponse({'success': False, 'error': 'Tipo de ausencia inválido.'}, status=400)

    try:
        fecha_inicio = datetime.strptime(fecha_inicio_raw, '%Y-%m-%d').date()
        fecha_fin = datetime.strptime(fecha_fin_raw, '%Y-%m-%d').date()
    except ValueError:
        return JsonResponse({'success': False, 'error': 'Fechas inválidas para el periodo solicitado.'}, status=400)

    if fecha_fin < fecha_inicio:
        return JsonResponse({'success': False, 'error': 'La fecha de fin no puede ser anterior a la fecha de inicio.'}, status=400)

    if _contar_dias_ausencia_efectivos(empresa, empleado, fecha_inicio, fecha_fin) <= 0:
        return JsonResponse({
            'success': False,
            'error': 'El periodo seleccionado corresponde únicamente a días de descanso según tu turno.',
        }, status=400)

    serie_folio_incapacidad = ''
    certificado_incapacidad = None
    if tipo == 'incapacidades':
        serie_folio_incapacidad, certificado_incapacidad, err_incap = _validar_datos_incapacidad(
            request, require_file=True
        )
        if err_incap:
            return JsonResponse({'success': False, 'error': err_incap}, status=400)

    estado_inicial = 'pendiente_jefe' if empleado.supervisor_empleado_id else 'pendiente_admin'
    ausencia = AusenciaEmpleado.objects.create(
        empresa=empresa,
        empleado=empleado,
        tipo=tipo,
        estado=estado_inicial,
        fecha_inicio=fecha_inicio,
        fecha_fin=fecha_fin,
        descripcion=descripcion,
        serie_folio_incapacidad=serie_folio_incapacidad,
        certificado_incapacidad=certificado_incapacidad,
        solicitado_por_empleado=True,
        registrado_por=request.user,
    )
    msg_pend = 'en espera de aprobación de tu jefe inmediato.' if estado_inicial == 'pendiente_jefe' else 'en espera de aprobación administrativa.'
    return JsonResponse({
        'success': True,
        'id': ausencia.id,
        'estado': estado_inicial,
        'message': f'Solicitud de {ausencia.get_tipo_display()} enviada ({msg_pend})',
    })


@login_required(login_url='/login/')
@require_POST
def portal_resolver_ausencia_jefe_ajax(request, ausencia_id):
    """1ª aprobación (o rechazo) de una solicitud de ausencia por el jefe inmediato (supervisor_empleado)."""
    empleado = getattr(request.user, 'empleado', None)
    if not empleado:
        return JsonResponse({'success': False, 'error': 'Acceso exclusivo para colaboradores.'}, status=403)

    empresa = empleado.empresa
    accion = (request.POST.get('accion') or '').strip().lower()
    if accion not in ('aprobar', 'rechazar'):
        return JsonResponse({'success': False, 'error': 'Acción inválida.'}, status=400)

    ausencia = get_object_or_404(
        AusenciaEmpleado,
        id=ausencia_id,
        empresa=empresa,
        empleado__supervisor_empleado=empleado,
    )
    if ausencia.estado != 'pendiente_jefe':
        return JsonResponse({'success': False, 'error': 'Esta solicitud ya no está pendiente de aprobación del jefe.'}, status=400)

    if accion == 'aprobar':
        ausencia.estado = 'pendiente_admin'
        ausencia.aprobado_jefe_por = request.user
        ausencia.fecha_aprobacion_jefe = timezone.now()
        ausencia.save(update_fields=['estado', 'aprobado_jefe_por', 'fecha_aprobacion_jefe', 'fecha_actualizacion'])
        if ausencia.empleado and ausencia.empleado.usuario_id:
            try:
                from notificaciones.utils import crear_notificacion
                rango_f = (
                    f"{ausencia.fecha_inicio:%d/%m/%Y}"
                    if ausencia.fecha_inicio == ausencia.fecha_fin
                    else f"{ausencia.fecha_inicio:%d/%m/%Y} al {ausencia.fecha_fin:%d/%m/%Y}"
                )
                crear_notificacion(
                    empresa,
                    request.user,
                    f"aprobó tu solicitud de {ausencia.get_tipo_display()} ({rango_f}) como jefe inmediato y pasó a Administración.",
                    link='/recursos-humanos/asistencias/portal/ausencias/',
                    propietario=ausencia.empleado.usuario,
                )
            except Exception:
                pass
        return JsonResponse({
            'success': True,
            'message': '1ª aprobación registrada. La solicitud pasó a aprobación administrativa.',
        })

    motivo = (request.POST.get('motivo') or '').strip()
    ausencia.estado = 'rechazada'
    ausencia.rechazado_por = request.user
    ausencia.fecha_rechazo = timezone.now()
    ausencia.motivo_rechazo = motivo
    ausencia.save(update_fields=['estado', 'rechazado_por', 'fecha_rechazo', 'motivo_rechazo', 'fecha_actualizacion'])
    if ausencia.empleado and ausencia.empleado.usuario_id:
        try:
            from notificaciones.utils import crear_notificacion
            rango_f = (
                f"{ausencia.fecha_inicio:%d/%m/%Y}"
                if ausencia.fecha_inicio == ausencia.fecha_fin
                else f"{ausencia.fecha_inicio:%d/%m/%Y} al {ausencia.fecha_fin:%d/%m/%Y}"
            )
            extra_m = f" Motivo: {motivo}" if motivo else ""
            crear_notificacion(
                empresa,
                request.user,
                f"rechazó tu solicitud de {ausencia.get_tipo_display()} ({rango_f}) como jefe inmediato.{extra_m}",
                link='/recursos-humanos/asistencias/portal/ausencias/',
                propietario=ausencia.empleado.usuario,
            )
        except Exception:
            pass
    return JsonResponse({'success': True, 'message': 'Solicitud de ausencia rechazada.'})


@login_required(login_url='/login/')
@require_POST
def portal_marcar_notificacion_ausencia_leida_ajax(request, ausencia_id):
    """Marca como vista por el colaborador la notificación de cambio de estado de su ausencia."""
    empleado = getattr(request.user, 'empleado', None)
    if not empleado:
        return JsonResponse({'success': False, 'error': 'Acceso exclusivo para colaboradores.'}, status=403)

    ausencia = get_object_or_404(
        AusenciaEmpleado,
        id=ausencia_id,
        empresa=empleado.empresa,
        empleado=empleado,
    )
    ausencia.notificacion_empleado_vista = True
    ausencia.save(update_fields=['notificacion_empleado_vista', 'fecha_actualizacion'])
    return JsonResponse({'success': True})


@login_required(login_url='/login/')
def asistencia_offline_bundle_json(request):
    """Entrega hora de servidor y perfiles faciales mínimos para operar en modo offline (Portal o Kiosco)."""
    modo = (request.GET.get('modo') or 'portal').strip().lower()
    ahora_srv = timezone.now()
    server_time_ms = int(ahora_srv.timestamp() * 1000)

    if modo == 'kiosco':
        if not user_has_hr_permission(request, 'checador', 'ver'):
            return JsonResponse({'success': False, 'error': 'Sin permiso para el Checador Kiosco.'}, status=403)
        empresa_actual = get_empresa_actual(request)
        empleados_qs = Empleado.objects.filter(
            empresa=empresa_actual,
            estado='activo',
            descriptor_facial__isnull=False,
        ).only('id', 'nombre', 'apellido_paterno', 'apellido_materno', 'num_empleado', 'departamento', 'descriptor_facial')
        empleados_data = []
        for emp in empleados_qs:
            desc = _parsear_descriptor_facial(emp.descriptor_facial)
            if desc is None:
                continue
            empleados_data.append({
                'id': emp.id,
                'nombre': f"{emp.nombre} {emp.apellido_paterno} {emp.apellido_materno or ''}".strip(),
                'num_empleado': emp.num_empleado or '--',
                'departamento': emp.departamento or '--',
                'descriptor_facial': desc,
            })
        return JsonResponse({
            'success': True,
            'modo': 'kiosco',
            'server_time_ms': server_time_ms,
            'empleados': empleados_data,
        })

    empleado = getattr(request.user, 'empleado', None)
    if not empleado:
        return JsonResponse({'success': False, 'error': 'Acceso exclusivo para colaboradores.'}, status=403)
    desc = _parsear_descriptor_facial(empleado.descriptor_facial)
    return JsonResponse({
        'success': True,
        'modo': 'portal',
        'server_time_ms': server_time_ms,
        'empleado': {
            'id': empleado.id,
            'nombre': f"{empleado.nombre} {empleado.apellido_paterno} {empleado.apellido_materno or ''}".strip(),
            'estado': empleado.estado,
            'dispositivo_token': empleado.dispositivo_token or '',
            'descriptor_facial': desc,
        },
    })


def service_worker_checador(request):
    """Sirve el Service Worker desde la raíz '/' para cachear vistas y modelos faciales en modo offline."""
    sw_code = r"""
const CACHE_NAME = 'checador-offline-v1';
const STATIC_ASSETS = [
    '/static/vendor/face-api/face-api.js',
    '/static/vendor/face-api/model/tiny_face_detector_model-weights_manifest.json',
    '/static/vendor/face-api/model/tiny_face_detector_model-shard1',
    '/static/vendor/face-api/model/face_landmark_68_model-weights_manifest.json',
    '/static/vendor/face-api/model/face_landmark_68_model-shard1',
    '/static/vendor/face-api/model/face_landmark_68_tiny_model-weights_manifest.json',
    '/static/vendor/face-api/model/face_landmark_68_tiny_model-shard1',
    '/static/vendor/face-api/model/face_expression_model-weights_manifest.json',
    '/static/vendor/face-api/model/face_expression_model-shard1',
    '/static/vendor/face-api/model/face_recognition_model-weights_manifest.json',
    '/static/vendor/face-api/model/face_recognition_model-shard1',
    '/static/js/checador-offline.js',
    '/static/js/utils.js',
];

self.addEventListener('install', (event) => {
    event.waitUntil(
        caches.open(CACHE_NAME).then((cache) => cache.addAll(STATIC_ASSETS)).catch(() => {})
    );
    self.skipWaiting();
});

self.addEventListener('activate', (event) => {
    event.waitUntil(
        caches.keys().then((keys) =>
            Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k)))
        )
    );
    self.clients.claim();
});

self.addEventListener('fetch', (event) => {
    const req = event.request;
    if (req.method !== 'GET') return;
    const url = new URL(req.url);

    // No cachear endpoints API dinámicos ni notificaciones
    if (
        url.pathname.startsWith('/notificaciones/') ||
        url.pathname.includes('offline-bundle') ||
        url.pathname.startsWith('/admin/')
    ) {
        return;
    }

    // Vistas del Portal y Kiosco: Network-first con fallback a caché para abrir offline
    if (
        url.origin === self.location.origin &&
        (url.pathname === '/recursos-humanos/asistencias/portal/' ||
         url.pathname === '/recursos-humanos/asistencias/checador/')
    ) {
        event.respondWith(
            fetch(req)
                .then((res) => {
                    if (res && res.status === 200) {
                        const clone = res.clone();
                        caches.open(CACHE_NAME).then((c) => c.put(req, clone));
                    }
                    return res;
                })
                .catch(() => caches.match(req))
        );
        return;
    }

    // Archivos estáticos locales y librerías CDN: Cache-first con actualización en caché
    if (
        url.pathname.startsWith('/static/') ||
        url.hostname.includes('cdn.jsdelivr.net') ||
        url.hostname.includes('fonts.googleapis.com') ||
        url.hostname.includes('fonts.gstatic.com')
    ) {
        event.respondWith(
            caches.match(req).then((cached) => {
                if (cached) return cached;
                return fetch(req).then((res) => {
                    if (res && (res.status === 200 || res.type === 'opaque')) {
                        const clone = res.clone();
                        caches.open(CACHE_NAME).then((c) => c.put(req, clone));
                    }
                    return res;
                });
            })
        );
    }
});
""".strip()
    resp = HttpResponse(sw_code, content_type='application/javascript')
    resp['Service-Worker-Allowed'] = '/'
    resp['Cache-Control'] = 'no-cache'
    return resp

