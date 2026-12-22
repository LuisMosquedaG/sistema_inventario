from django.shortcuts import render, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse, HttpResponse
from django.core.paginator import Paginator
from django.views.decorators.http import require_POST
from django.db import transaction
from django.db.models import Q
from decimal import Decimal, ROUND_HALF_UP
import openpyxl
import math
import re
import csv
from datetime import datetime, date

from ..models import Empleado, Contrato, Contratista, Nomina, Beneficiario, ImportacionSUA, TrabajadorSUA, FechaTrabajoContrato
from preferencias.models import Sucursal
from preferencias.permissions import require_hr_permission
from .utils import get_empresa_actual
from notificaciones.utils import crear_notificacion

@login_required(login_url='/login/')
@require_hr_permission('nomina', 'ver')
def lista_nomina(request):
    empresa_actual = get_empresa_actual(request)
    if not empresa_actual:
        return render(request, 'error_sin_empresa.html')

    nominas = Nomina.objects.filter(empresa=empresa_actual).select_related('empleado', 'sucursal').order_by('-fecha_pago', 'nombre')

    # Filtros
    q = request.GET.get('q', '').strip()
    f_folio = request.GET.get('folio', '').strip()
    f_uuid = request.GET.get('uuid', '').strip()
    f_colaborador = request.GET.get('colaborador', '').strip()
    f_rfc_contratista = request.GET.get('rfc_contratista', '').strip()
    f_fecha_pago = request.GET.get('fecha_pago', '').strip()
    f_sucursal = request.GET.get('sucursal')
    if f_sucursal is None:
        f_sucursal = str(request.session.get('sucursal_id') or '')
    else:
        f_sucursal = f_sucursal.strip()

    if q:
        nominas = nominas.filter(
            Q(nombre__icontains=q) |
            Q(rfc__icontains=q) |
            Q(curp__icontains=q) |
            Q(nss__icontains=q) |
            Q(folio__icontains=q) |
            Q(uuid__icontains=q) |
            Q(rfc_contratista__icontains=q)
        ).distinct()
    
    if f_folio: nominas = nominas.filter(folio__icontains=f_folio)
    if f_uuid: nominas = nominas.filter(uuid__icontains=f_uuid)
    if f_colaborador: nominas = nominas.filter(nombre__icontains=f_colaborador)
    if f_rfc_contratista: nominas = nominas.filter(rfc_contratista__icontains=f_rfc_contratista)
    if f_fecha_pago: nominas = nominas.filter(fecha_pago=f_fecha_pago)
    if f_sucursal: nominas = nominas.filter(sucursal_id=f_sucursal)

    nominas = nominas.order_by('-fecha_pago', 'nombre')
    paginator = Paginator(nominas, 20); page_number = request.GET.get('page'); page_obj = paginator.get_page(page_number)
    sucursales = Sucursal.objects.filter(empresa=empresa_actual).order_by('nombre')
    empleados = Empleado.objects.filter(empresa=empresa_actual).order_by('apellido_paterno')
    contratistas = Contratista.objects.filter(empresa=empresa_actual).order_by('nombre_razon_social')

    return render(request, 'recursos_humanos/lista_nomina.html', {
        'page_obj': page_obj, 'sucursales': sucursales, 'empleados': empleados, 'contratistas': contratistas, 'empresa': empresa_actual,
        'filtros': {'q': q, 'folio': f_folio, 'uuid': f_uuid, 'colaborador': f_colaborador, 'rfc_contratista': f_rfc_contratista, 'fecha_pago': f_fecha_pago, 'sucursal': f_sucursal}
    })

@login_required(login_url='/login/')
@require_hr_permission('nomina', 'ver', json_response=True)
def obtener_nomina_json(request, id):
    empresa_actual = get_empresa_actual(request)
    try:
        nom = Nomina.objects.get(id=id, empresa=empresa_actual)
        def safe_decimal(val): return str(val) if val is not None else '0.00'
        data = {
            'id': nom.id, 'empleado': nom.empleado_id or '', 'periodo': nom.periodo, 'uso_cfdi': nom.uso_cfdi, 'uuid': nom.uuid or '', 'tipo_nomina': nom.tipo_nomina, 'serie': nom.serie or '', 'folio': nom.folio or '', 'fecha_emision': nom.fecha_emision.strftime('%Y-%m-%dT%H:%M') if nom.fecha_emision else '', 'fecha_certificacion': nom.fecha_certificacion.strftime('%Y-%m-%dT%H:%M') if nom.fecha_certificacion else '', 'fecha_pago': nom.fecha_pago.isoformat() if nom.fecha_pago else '', 'fecha_inicial_pago': nom.fecha_inicial_pago.isoformat() if nom.fecha_inicial_pago else '', 'fecha_final_pago': nom.fecha_final_pago.isoformat() if nom.fecha_final_pago else '', 'dias_pagados': safe_decimal(nom.dias_pagados), 'rfc': nom.rfc, 'curp': nom.curp, 'nss': nom.nss, 'nombre': nom.nombre, 'rfc_contratista': nom.rfc_contratista or '', 'sdi': safe_decimal(nom.sdi), 'sbc': safe_decimal(nom.sbc), 'vacaciones_exento': safe_decimal(nom.vacaciones_exento), 'vacaciones_dignas_exento': safe_decimal(nom.vacaciones_dignas_exento), 'aguinaldo_exento': safe_decimal(nom.aguinaldo_exento), 'sueldo_gravado': safe_decimal(nom.sueldo_gravado), 'vacaciones_gravado': safe_decimal(nom.vacaciones_gravado), 'vacaciones_dignas_gravado': safe_decimal(nom.vacaciones_dignas_gravado), 'aguinaldo_gravado': safe_decimal(nom.aguinaldo_gravado),
            'estado': nom.estado,
            'percepciones_detalladas': nom.percepciones_detalladas or {},
        }
        return JsonResponse({'success': True, 'data': data})
    except Nomina.DoesNotExist: return JsonResponse({'success': False, 'error': 'Registro de nómina no encontrado.'})
    except Exception as e: return JsonResponse({'success': False, 'error': f'Error en el servidor: {str(e)}'})

@login_required(login_url='/login/')
@require_POST
def crear_nomina_ajax(request):
    empresa_actual = get_empresa_actual(request)
    try:
        data = request.POST; sucursal_id = request.session.get('sucursal_id'); empleado_id = data.get('empleado')
        empleado = Empleado.objects.get(id=empleado_id, empresa=empresa_actual) if empleado_id else None
        
        sat_codes = [
            "001", "002", "003", "004", "005", "006", "009", "010", "011", "012", "013", "014", "015", "019", "020", "021", "022", "023", "024", "025", "026", "027", "028", "029", "030", "031", "032", "033", "034", "035", "036", "037", "038", "039", "044", "045", "046", "047", "048", "049", "050", "051", "052", "053", "054", "055", "056", "057"
        ]
        percepciones_detalladas_dict = {}
        for code in sat_codes:
            grav = data.get(f'p_{code}_gravado', '0')
            exen = data.get(f'p_{code}_exento', '0')
            try: g_val = float(grav)
            except: g_val = 0.0
            try: e_val = float(exen)
            except: e_val = 0.0
            if g_val > 0 or e_val > 0:
                percepciones_detalladas_dict[code] = {'gravado': g_val, 'exento': e_val}
        
        # Sincronizar campos legacy
        sueldo_gravado = Decimal(str(percepciones_detalladas_dict.get('001', {}).get('gravado', 0)))
        vacaciones_gravado = Decimal(str(percepciones_detalladas_dict.get('021', {}).get('gravado', 0)))
        vacaciones_exento = Decimal(str(percepciones_detalladas_dict.get('021', {}).get('exento', 0)))
        aguinaldo_gravado = Decimal(str(percepciones_detalladas_dict.get('002', {}).get('gravado', 0)))
        aguinaldo_exento = Decimal(str(percepciones_detalladas_dict.get('002', {}).get('exento', 0)))
        
        # Si se editan los legacy directamente en un formulario antiguo o fallback
        if not percepciones_detalladas_dict:
            sueldo_gravado = Decimal(data.get('sueldo_gravado', '0'))
            vacaciones_gravado = Decimal(data.get('vacaciones_gravado', '0'))
            vacaciones_exento = Decimal(data.get('vacaciones_exento', '0'))
            aguinaldo_gravado = Decimal(data.get('aguinaldo_gravado', '0'))
            aguinaldo_exento = Decimal(data.get('aguinaldo_exento', '0'))
            
            # Re-poblar el dict de percepciones
            if sueldo_gravado > 0:
                percepciones_detalladas_dict['001'] = {'gravado': float(sueldo_gravado), 'exento': 0.0}
            if aguinaldo_gravado > 0 or aguinaldo_exento > 0:
                percepciones_detalladas_dict['002'] = {'gravado': float(aguinaldo_gravado), 'exento': float(aguinaldo_exento)}
            if vacaciones_gravado > 0 or vacaciones_exento > 0:
                percepciones_detalladas_dict['021'] = {'gravado': float(vacaciones_gravado), 'exento': float(vacaciones_exento)}

        vacaciones_dignas_gravado = Decimal(data.get('vacaciones_dignas_gravado', '0'))
        vacaciones_dignas_exento = Decimal(data.get('vacaciones_dignas_exento', '0'))
        
        nueva_nom = Nomina(
            empresa=empresa_actual, sucursal_id=sucursal_id, empleado=empleado, periodo=data.get('periodo'), uso_cfdi=data.get('uso_cfdi', 'CN01'), uuid=data.get('uuid'), tipo_nomina=data.get('tipo_nomina', 'O'), serie=data.get('serie'), folio=data.get('folio'), fecha_emision=data.get('fecha_emision') or None, fecha_certificacion=data.get('fecha_certificacion') or None, fecha_pago=data.get('fecha_pago') or None, fecha_inicial_pago=data.get('fecha_inicial_pago') or None, fecha_final_pago=data.get('fecha_final_pago') or None, dias_pagados=Decimal(data.get('dias_pagados', '0')), rfc=data.get('rfc', '').upper(), curp=data.get('curp', '').upper(), nss=data.get('nss', ''), nombre=data.get('nombre', ''), rfc_contratista=data.get('rfc_contratista', '').upper(), sdi=Decimal(data.get('sdi', '0')), sbc=Decimal(data.get('sbc', '0')), vacaciones_exento=vacaciones_exento, vacaciones_dignas_exento=vacaciones_dignas_exento, aguinaldo_exento=aguinaldo_exento, sueldo_gravado=sueldo_gravado, vacaciones_gravado=vacaciones_gravado, vacaciones_dignas_gravado=vacaciones_dignas_gravado, aguinaldo_gravado=aguinaldo_gravado, percepciones_detalladas=percepciones_detalladas_dict,
            estado=data.get('estado', 'vigente'),
            creado_por=request.user
        )
        nueva_nom.save()
        crear_notificacion(
            empresa=empresa_actual,
            actor=request.user,
            mensaje=f'creó el recibo de nómina {nueva_nom.nombre} - {nueva_nom.periodo}',
            link='/recursos-humanos/nomina/',
            propietario=request.user
        )
        return JsonResponse({'success': True, 'message': 'Nómina registrada correctamente.'})
    except Exception as e: return JsonResponse({'success': False, 'error': str(e)})

@login_required(login_url='/login/')
@require_POST
def editar_nomina_ajax(request, id):
    empresa_actual = get_empresa_actual(request)
    try:
        nom = Nomina.objects.get(id=id, empresa=empresa_actual); data = request.POST
        nom.empleado_id = data.get('empleado') or None; nom.periodo = data.get('periodo'); nom.uso_cfdi = data.get('uso_cfdi', 'CN01'); nom.uuid = data.get('uuid'); nom.tipo_nomina = data.get('tipo_nomina'); nom.serie = data.get('serie'); nom.folio = data.get('folio'); nom.fecha_emision = data.get('fecha_emision') or None; nom.fecha_certificacion = data.get('fecha_certificacion') or None; nom.fecha_pago = data.get('fecha_pago') or None; nom.fecha_inicial_pago = data.get('fecha_inicial_pago') or None; nom.fecha_final_pago = data.get('fecha_final_pago') or None; nom.dias_pagados = Decimal(data.get('dias_pagados', '0')); nom.rfc = data.get('rfc', '').upper(); nom.curp = data.get('curp', '').upper(); nom.nss = data.get('nss', ''); nom.nombre = data.get('nombre', ''); nom.rfc_contratista = data.get('rfc_contratista', '').upper(); nom.sdi = Decimal(data.get('sdi', '0')); nom.sbc = Decimal(data.get('sbc', '0')); nom.estado = data.get('estado', 'vigente')
        
        sat_codes = [
            "001", "002", "003", "004", "005", "006", "009", "010", "011", "012", "013", "014", "015", "019", "020", "021", "022", "023", "024", "025", "026", "027", "028", "029", "030", "031", "032", "033", "034", "035", "036", "037", "038", "039", "044", "045", "046", "047", "048", "049", "050", "051", "052", "053", "054", "055", "056", "057"
        ]
        percepciones_detalladas_dict = {}
        for code in sat_codes:
            grav = data.get(f'p_{code}_gravado', '0')
            exen = data.get(f'p_{code}_exento', '0')
            try: g_val = float(grav)
            except: g_val = 0.0
            try: e_val = float(exen)
            except: e_val = 0.0
            if g_val > 0 or e_val > 0:
                percepciones_detalladas_dict[code] = {'gravado': g_val, 'exento': e_val}
        
        # Sincronizar campos legacy
        nom.sueldo_gravado = Decimal(str(percepciones_detalladas_dict.get('001', {}).get('gravado', 0)))
        nom.vacaciones_gravado = Decimal(str(percepciones_detalladas_dict.get('021', {}).get('gravado', 0)))
        nom.vacaciones_exento = Decimal(str(percepciones_detalladas_dict.get('021', {}).get('exento', 0)))
        nom.aguinaldo_gravado = Decimal(str(percepciones_detalladas_dict.get('002', {}).get('gravado', 0)))
        nom.aguinaldo_exento = Decimal(str(percepciones_detalladas_dict.get('002', {}).get('exento', 0)))
        
        # Si se editan los legacy directamente en un formulario antiguo o fallback
        if not percepciones_detalladas_dict:
            nom.sueldo_gravado = Decimal(data.get('sueldo_gravado', '0'))
            nom.vacaciones_gravado = Decimal(data.get('vacaciones_gravado', '0'))
            nom.vacaciones_exento = Decimal(data.get('vacaciones_exento', '0'))
            nom.aguinaldo_gravado = Decimal(data.get('aguinaldo_gravado', '0'))
            nom.aguinaldo_exento = Decimal(data.get('aguinaldo_exento', '0'))
            
            # Re-poblar el dict de percepciones
            if nom.sueldo_gravado > 0:
                percepciones_detalladas_dict['001'] = {'gravado': float(nom.sueldo_gravado), 'exento': 0.0}
            if nom.aguinaldo_gravado > 0 or nom.aguinaldo_exento > 0:
                percepciones_detalladas_dict['002'] = {'gravado': float(nom.aguinaldo_gravado), 'exento': float(nom.aguinaldo_exento)}
            if nom.vacaciones_gravado > 0 or nom.vacaciones_exento > 0:
                percepciones_detalladas_dict['021'] = {'gravado': float(nom.vacaciones_gravado), 'exento': float(nom.vacaciones_exento)}

        nom.vacaciones_dignas_gravado = Decimal(data.get('vacaciones_dignas_gravado', '0'))
        nom.vacaciones_dignas_exento = Decimal(data.get('vacaciones_dignas_exento', '0'))
        nom.percepciones_detalladas = percepciones_detalladas_dict
        nom.save()
        crear_notificacion(
            empresa=empresa_actual,
            actor=request.user,
            mensaje=f'editó el recibo de nómina {nom.nombre} - {nom.periodo}',
            link='/recursos-humanos/nomina/',
            propietario=nom.creado_por or request.user
        )
        return JsonResponse({'success': True, 'message': 'Nómina actualizada correctamente.'})
    except Exception as e: return JsonResponse({'success': False, 'error': str(e)})

@login_required(login_url='/login/')
@require_POST
def eliminar_nomina_ajax(request, id):
    empresa_actual = get_empresa_actual(request)
    try:
        nom = Nomina.objects.get(id=id, empresa=empresa_actual)
        crear_notificacion(
            empresa=empresa_actual,
            actor=request.user,
            mensaje=f'eliminó el recibo de nómina {nom.nombre} - {nom.periodo}',
            link='/recursos-humanos/nomina/',
            propietario=nom.creado_por or request.user
        )
        nom.delete()
        return JsonResponse({'success': True, 'message': 'Registro de nómina eliminado correctamente.'})
    except Exception as e: return JsonResponse({'success': False, 'error': str(e)})

@login_required(login_url='/login/')
@require_POST
@require_hr_permission('nomina', 'importador', json_response=True)
def importar_nomina_ajax(request):
    empresa_actual = get_empresa_actual(request); archivo = request.FILES.get('archivo')
    if not archivo: return JsonResponse({'success': False, 'error': 'No se proporcionó ningún archivo.'})
    try:
        wb = openpyxl.load_workbook(archivo, data_only=True); sheet = wb.active
        headers = [str(cell.value).strip() if cell.value else "" for cell in sheet[1]]; col_map = {h: i for i, h in enumerate(headers) if h}
        def get_val(row, h, d=None): i = col_map.get(h); return row[i].value if i is not None and row[i].value is not None else d
        def to_dec(v):
            try: x = str(v or 0).replace(',', '').replace('$', '').strip(); return Decimal(x) if x else Decimal('0')
            except: return Decimal('0')
        def to_d(v):
            if isinstance(v, datetime): return v.date()
            if isinstance(v, str):
                for f in ('%Y-%m-%d','%d/%m/%Y'):
                    try: return datetime.strptime(v,f).date()
                    except: pass
            return None
        sucursal_id = request.session.get('sucursal_id'); count = 0
        for row in sheet.iter_rows(min_row=2):
            curp_f = str(get_val(row, 'CURP', '')).strip().upper(); nss_f = str(get_val(row, 'No Seguro social', '')).strip()
            if not curp_f or not nss_f: continue
            empleado = Empleado.objects.filter(empresa=empresa_actual, curp=curp_f, nss=nss_f).first()
            tipo_nom = 'E' if 'EXTRAORDINARIA' in str(get_val(row,'Tipo nomina','O')).upper() else 'O'
            estado_val = str(get_val(row, 'Estado', 'vigente')).strip().lower()
            if not estado_val or estado_val not in ['vigente', 'cancelado']:
                estado_val = str(get_val(row, 'Estatus', 'vigente')).strip().lower()
            if estado_val not in ['vigente', 'cancelado']:
                estado_val = 'vigente'
            nueva_nom = Nomina(
                empresa=empresa_actual, sucursal_id=sucursal_id, empleado=empleado, periodo=str(get_val(row,'Periodo','')), uso_cfdi=str(get_val(row,'Uso CFDI','CN01')), uuid=str(get_val(row,'UUID','')), tipo_nomina=tipo_nom, serie=str(get_val(row,'Serie','')), folio=str(get_val(row,'Folio','')), fecha_pago=to_d(get_val(row,'Fecha pago')), rfc=str(get_val(row,'RFC receptor','')), curp=curp_f, nss=nss_f, nombre=str(get_val(row,'Razon receptor','')), rfc_contratista=str(get_val(row,'RFC emisor','')), sdi=to_dec(get_val(row,'Salario diario integrado')), sbc=to_dec(get_val(row,'Salario base cot apor')), sueldo_gravado=to_dec(get_val(row,'001/P001/Gravado/SUELDO')),
                estado=estado_val,
                creado_por=request.user
            )
            nueva_nom.save(); count += 1
        crear_notificacion(
            empresa=empresa_actual,
            actor=request.user,
            mensaje='importó recibos de nómina',
            link='/recursos-humanos/nomina/',
            propietario=request.user
        )
        return JsonResponse({'success': True, 'message': f'Se importaron {count} registros.'})
    except Exception as e: return JsonResponse({'success': False, 'error': str(e)})


@login_required(login_url='/login/')
@require_hr_permission('nomina', 'importador')
def descargar_plantilla_nomina(request):
    """Genera y descarga la plantilla Excel oficial compatible con importar_nomina_ajax."""
    from openpyxl.styles import Font, Alignment, PatternFill, Border, Side

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Plantilla_Nominas"

    headers = [
        "Periodo",
        "Uso CFDI",
        "UUID",
        "Tipo nomina",
        "Serie",
        "Folio",
        "Fecha pago",
        "RFC receptor",
        "CURP",
        "No Seguro social",
        "Razon receptor",
        "RFC emisor",
        "Salario diario integrado",
        "Salario base cot apor",
        "001/P001/Gravado/SUELDO",
        "Estado",
    ]

    fill_header = PatternFill(start_color="00B8B9", end_color="00B8B9", fill_type="solid")
    font_header = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    align_center = Alignment(horizontal="center", vertical="center")
    border_thin = Border(
        left=Side(style='thin', color="CCCCCC"),
        right=Side(style='thin', color="CCCCCC"),
        top=Side(style='thin', color="CCCCCC"),
        bottom=Side(style='thin', color="CCCCCC"),
    )

    ws.row_dimensions[1].height = 26
    for col_idx, header in enumerate(headers, 1):
        cell = ws.cell(row=1, column=col_idx, value=header)
        cell.fill = fill_header
        cell.font = font_header
        cell.alignment = align_center
        cell.border = border_thin
        col_letter = openpyxl.utils.get_column_letter(col_idx)
        ws.column_dimensions[col_letter].width = max(len(header) + 6, 16)

    sample_row = [
        "2026-01 Q1",
        "CN01",
        "00000000-0000-0000-0000-000000000001",
        "O",
        "NOM",
        "1001",
        "2026-01-15",
        "HELC900101ABC",
        "HELC900101HDFRRL01",
        "12345678901",
        "HERNANDEZ LOPEZ CARLOS",
        "EEM010101AAA",
        "450.00",
        "450.00",
        "6750.00",
        "vigente",
    ]
    ws.row_dimensions[2].height = 20
    for col_idx, val in enumerate(sample_row, 1):
        cell = ws.cell(row=2, column=col_idx, value=val)
        cell.border = border_thin

    response = HttpResponse(content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response['Content-Disposition'] = 'attachment; filename="Plantilla_Importador_Nominas.xlsx"'
    wb.save(response)
    return response

@login_required(login_url='/login/')
@require_POST
def actualizar_datos_trabajadores_nomina_ajax(request):
    empresa_actual = get_empresa_actual(request)
    try:
        empleados_map = {re.sub(r'[^A-Z0-9]', '', (e.rfc or '').upper()): e for e in Empleado.objects.filter(empresa=empresa_actual) if e.rfc}
        nominas = Nomina.objects.filter(empresa=empresa_actual); actualizados = 0
        for nom in nominas:
            rfc_nom = re.sub(r'[^A-Z0-9]', '', (nom.rfc or '').upper()); empleado = empleados_map.get(rfc_nom)
            if empleado:
                c = False
                if not nom.nss and empleado.nss: nom.nss = empleado.nss; c = True
                if not nom.curp and empleado.curp: nom.curp = empleado.curp; c = True
                if (not nom.sdi or nom.sdi == 0) and empleado.sdi: nom.sdi = empleado.sdi; c = True
                if not nom.empleado: nom.empleado = empleado; c = True
                if c: nom.save(); actualizados += 1
        return JsonResponse({'success': True, 'message': f'Actualizados {actualizados} recibos.'})
    except Exception as e: return JsonResponse({'success': False, 'error': str(e)})

@login_required(login_url='/login/')
@require_hr_permission('nomina', 'exportador')
def exportar_nominas_excel(request):
    empresa_actual = get_empresa_actual(request)
    nominas = Nomina.objects.filter(empresa=empresa_actual).select_related('empleado', 'sucursal')
    q = request.GET.get('q','').strip(); f_folio = request.GET.get('folio','').strip(); f_uuid = request.GET.get('uuid','').strip(); f_col = request.GET.get('colaborador','').strip(); f_rfc = request.GET.get('rfc_contratista','').strip(); f_pago = request.GET.get('fecha_pago','').strip(); f_suc = request.GET.get('sucursal','').strip()
    if q: nominas = nominas.filter(Q(nombre__icontains=q)|Q(rfc__icontains=q)|Q(curp__icontains=q)|Q(nss__icontains=q)|Q(folio__icontains=q)|Q(uuid__icontains=q)).distinct()
    if f_folio: nominas = nominas.filter(folio__icontains=f_folio)
    if f_uuid: nominas = nominas.filter(uuid__icontains=f_uuid)
    if f_col: nominas = nominas.filter(nombre__icontains=f_col)
    if f_rfc: nominas = nominas.filter(rfc_contratista__icontains=f_rfc)
    if f_pago: nominas = nominas.filter(fecha_pago=f_pago)
    if f_suc: nominas = nominas.filter(sucursal_id=f_suc)
    nominas = nominas.order_by('-fecha_pago', 'nombre')
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = "Nominas"
    from openpyxl.styles import Font, Alignment
    h_font = Font(bold=True)
    
    CONCEPTOS_SAT = {
        "001": "Sueldos y Salarios (001)",
        "002": "Aguinaldo (002)",
        "003": "PTU (003)",
        "004": "Reembolso Gastos Medicos (004)",
        "005": "Fondo de Ahorro (005)",
        "006": "Caja de ahorro (006)",
        "009": "Contribuciones Cargo Trabajador (009)",
        "010": "Premios puntualidad (010)",
        "011": "Prima Seguro de vida (011)",
        "012": "Seguro Gastos Medicos Mayores (012)",
        "013": "Cuotas Sindicales (013)",
        "014": "Subsidios incapacidad (014)",
        "015": "Becas (015)",
        "019": "Horas extra (019)",
        "020": "Prima dominical (020)",
        "021": "Prima vacacional (021)",
        "022": "Prima antiguedad (022)",
        "023": "Pagos separacion (023)",
        "024": "Seguro retiro (024)",
        "025": "Indemnizaciones (025)",
        "026": "Reembolso funeral (026)",
        "027": "Seguridad social patronal (027)",
        "028": "Comisiones (028)",
        "029": "Vales despensa (029)",
        "030": "Vales restaurante (030)",
        "031": "Vales gasolina (031)",
        "032": "Vales ropa (032)",
        "033": "Ayuda renta (033)",
        "034": "Ayuda utiles (034)",
        "035": "Ayuda anteojos (035)",
        "036": "Ayuda transporte (036)",
        "037": "Ayuda funeral (037)",
        "038": "Otros ingresos salarios (038)",
        "039": "Jubilaciones retiro (039)",
        "044": "Jubilaciones parcialidades (044)",
        "045": "Ingresos acciones (045)",
        "046": "Ingresos asimilados (046)",
        "047": "Alimentacion (047)",
        "048": "Habitacion (048)",
        "049": "Premios asistencia (049)",
        "050": "Viaticos (050)",
        "051": "Jubilacion parcialidades extre (051)",
        "052": "Jubilacion parcialidades laudo (052)",
        "053": "Jubilacion exhibicion laudo (053)",
        "054": "Dias descanso laborados (054)",
        "055": "Dias descanso obligatorios (055)",
        "056": "Prevision social (056)",
        "057": "Premios concursos (057)"
    }
    
    headers = [
        "Folio", "Serie", "UUID", "Uso CFDI", "Tipo Nomina", "Estado", "Periodo", 
        "Fecha Emision", "Fecha Certificacion", "Fecha Pago", "Fecha Inicial", "Fecha Final", 
        "Dias Pagados", "Colaborador", "RFC", "CURP", "NSS", "RFC Contratista", "SDI", "SBC",
        "Sueldo (Gravado)", "Vacaciones (Gravado)", "Vacaciones (Exento)", 
        "Vacaciones Dignas (Gravado)", "Vacaciones Dignas (Exento)", 
        "Aguinaldo (Gravado)", "Aguinaldo (Exento)"
    ]
    
    for code in sorted(CONCEPTOS_SAT.keys()):
        headers.append(f"{CONCEPTOS_SAT[code]} - Gravado")
        headers.append(f"{CONCEPTOS_SAT[code]} - Exento")
        
    headers.append("Sucursal")
    
    for i, h in enumerate(headers, 1):
        c = ws.cell(row=1, column=i, value=h); c.font = h_font; c.alignment = Alignment(horizontal="center")
        
    for r_idx, nom in enumerate(nominas, 2):
        data = [
            nom.folio, nom.serie, nom.uuid, nom.uso_cfdi, "O" if nom.tipo_nomina=='O' else "E", nom.get_estado_display(), nom.periodo, 
            nom.fecha_emision, nom.fecha_certificacion, nom.fecha_pago, nom.fecha_inicial_pago, nom.fecha_final_pago, 
            nom.dias_pagados, nom.nombre, nom.rfc, nom.curp, nom.nss, nom.rfc_contratista, nom.sdi, nom.sbc,
            nom.sueldo_gravado, nom.vacaciones_gravado, nom.vacaciones_exento, 
            nom.vacaciones_dignas_gravado, nom.vacaciones_dignas_exento, 
            nom.aguinaldo_gravado, nom.aguinaldo_exento
        ]
        
        concept_data = nom.percepciones_detalladas or {}
        for code in sorted(CONCEPTOS_SAT.keys()):
            vals = concept_data.get(code, {})
            gravado = vals.get('gravado', 0.0)
            exento = vals.get('exento', 0.0)
            data.append(Decimal(str(gravado)))
            data.append(Decimal(str(exento)))
            
        data.append(nom.sucursal.nombre if nom.sucursal else "General")
        
        from django.utils import timezone

        for c_idx, val in enumerate(data, 1):
            if isinstance(val, datetime):
                if timezone.is_aware(val):
                    val = timezone.localtime(val).replace(tzinfo=None)
                else:
                    val = val.replace(tzinfo=None)
                cl = ws.cell(row=r_idx, column=c_idx, value=val)
                cl.number_format = 'yyyy-mm-dd hh:mm:ss'
            elif isinstance(val, date):
                cl = ws.cell(row=r_idx, column=c_idx, value=val)
                cl.number_format = 'yyyy-mm-dd'
            elif isinstance(val, Decimal):
                cl = ws.cell(row=r_idx, column=c_idx, value=val)
                cl.number_format = '#,##0.00'
            else:
                cl = ws.cell(row=r_idx, column=c_idx, value=val)
    response = HttpResponse(content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'); response['Content-Disposition'] = 'attachment; filename="Listado_Nominas.xlsx"'; wb.save(response); return response

@login_required(login_url='/login/')
@require_hr_permission('contratistas', 'reporte_trabajadores')
def exportar_sisub_trabajadores(request, id):
    empresa_actual = get_empresa_actual(request); contratista = get_object_or_404(Contratista, id=id, empresa=empresa_actual)
    cuat = int(request.GET.get('cuatrimestre', 1)); anio_val = request.GET.get('anio', ''); formato = request.GET.get('formato', 'excel')
    incluir_var = request.GET.get('percepciones_var', '1') == '1'
    if not anio_val: return HttpResponse("Año requerido", status=400)
    anio = int(anio_val); meses_filtro = {1:[1,2,3,4], 2:[5,6,7,8], 3:[9,10,11,12]}.get(cuat)
    
    import datetime
    if cuat == 1:
        cuat_start = datetime.date(anio, 1, 1)
        cuat_end = datetime.date(anio, 4, 30)
    elif cuat == 2:
        cuat_start = datetime.date(anio, 5, 1)
        cuat_end = datetime.date(anio, 8, 31)
    else:
        cuat_start = datetime.date(anio, 9, 1)
        cuat_end = datetime.date(anio, 12, 31)

    contratos = Contrato.objects.filter(
        contratista=contratista,
        empresa=empresa_actual,
        fecha_inicio__lte=cuat_end
    ).filter(
        Q(fecha_fin__isnull=True) | Q(fecha_fin__gte=cuat_start)
    ).filter(
        Q(vigencia_contrato__isnull=True) | Q(vigencia_contrato__gte=cuat_start)
    ).order_by('fecha_inicio', 'id').prefetch_related('empleados', 'beneficiario')

    emp_contratos_map = {}
    emp_ids_map = {}
    for c in contratos:
        for e in c.empleados.all():
            n = re.sub(r'[^0-9]', '', e.nss) if e.nss else ""
            curp = re.sub(r'[^A-Z0-9]', '', (e.curp or '').upper())
            n1 = f"{e.nombre} {e.apellido_paterno} {e.apellido_materno}".strip().upper()
            n2 = f"{e.apellido_paterno} {e.apellido_materno} {e.nombre}".strip().upper()
            for k in (n, curp, n1, n2):
                if not k:
                    continue
                lst = emp_contratos_map.setdefault(k, [])
                if all(existing.id != c.id for existing in lst):
                    lst.append(c)
                emp_ids_map.setdefault(k, set()).add(e.id)

    def _get_worker_contracts(n_val, curp_val, name_val):
        seen_ids = set()
        result = []
        for k in (n_val, curp_val, name_val):
            if not k:
                continue
            for c in emp_contratos_map.get(k, ()):
                if c.id not in seen_ids:
                    seen_ids.add(c.id)
                    result.append(c)
        return result

    def _get_worker_emp_ids(n_val, curp_val, name_val):
        ids = set()
        for k in (n_val, curp_val, name_val):
            if k:
                ids.update(emp_ids_map.get(k, ()))
        return ids

    # Pre-cargar fechas de trabajo realizado del cuatrimestre para determinar dirección predominante / última
    fechas_trabajo_by_emp = {}
    for ft in FechaTrabajoContrato.objects.filter(
        empresa=empresa_actual,
        contrato__in=contratos,
        fecha_trabajo__gte=cuat_start,
        fecha_trabajo__lte=cuat_end
    ).select_related('beneficiario', 'contrato__beneficiario'):
        ben_ft = ft.beneficiario or (ft.contrato.beneficiario if ft.contrato else None)
        if not ben_ft:
            continue
        bim_ft = (ft.fecha_trabajo.month + 1) // 2
        fechas_trabajo_by_emp.setdefault(ft.empleado_id, []).append(
            (bim_ft, ft.fecha_trabajo, ft.id, ben_ft)
        )

    def _resolve_contrato_folio_and_ben(n_val, curp_val, name_val, bim_val):
        worker_contracts = _get_worker_contracts(n_val, curp_val, name_val)
        folios = []
        for c in worker_contracts:
            f_clean = (c.folio or '').strip()
            if f_clean and f_clean not in folios:
                folios.append(f_clean)
        contrato_folio = ". ".join(folios) if folios else "S/F"

        emp_ids = _get_worker_emp_ids(n_val, curp_val, name_val)
        entries_bim = []
        entries_cuat = []
        for eid in emp_ids:
            for item in fechas_trabajo_by_emp.get(eid, ()):
                entries_cuat.append(item)
                if item[0] == bim_val:
                    entries_bim.append(item)

        entries_eval = entries_bim if entries_bim else entries_cuat
        ben_selected = None
        if entries_eval:
            stats = {}
            for _, ft_fecha, ft_id, ben_ft in entries_eval:
                st = stats.get(ben_ft.id)
                if not st:
                    stats[ben_ft.id] = {'count': 1, 'max_date': ft_fecha, 'max_id': ft_id, 'ben': ben_ft}
                else:
                    st['count'] += 1
                    if (ft_fecha, ft_id) > (st['max_date'], st['max_id']):
                        st['max_date'] = ft_fecha
                        st['max_id'] = ft_id
                        st['ben'] = ben_ft
            winner = max(stats.values(), key=lambda x: (x['count'], x['max_date'], x['max_id']))
            ben_selected = winner['ben']
        else:
            bens_fallback = [c.beneficiario for c in worker_contracts if c.beneficiario]
            if bens_fallback:
                ben_selected = bens_fallback[-1]

        return contrato_folio, ben_selected

    # Buscar todas las nóminas de este periodo en la empresa que NO estén canceladas
    nominas_cuat = Nomina.objects.filter(
        empresa=empresa_actual
    ).exclude(
        estado='cancelado'
    ).filter(
        Q(fecha_pago__year=anio, fecha_pago__month__in=meses_filtro) |
        Q(fecha_pago__isnull=True, fecha_final_pago__year=anio, fecha_final_pago__month__in=meses_filtro) |
        Q(fecha_pago__isnull=True, fecha_final_pago__isnull=True, fecha_inicial_pago__year=anio, fecha_inicial_pago__month__in=meses_filtro)
    )

    rfc_clean_input = re.sub(r'[^A-Z0-9]', '', contratista.rfc.upper())
    
    recibos = []
    for r in nominas_cuat:
        n_clean = re.sub(r'[^0-9]','',r.nss or '')
        curp_clean = re.sub(r'[^A-Z0-9]','',(r.curp or '').upper())
        name_clean = (r.nombre or '').strip().upper()
        
        # 1. ¿Coincide el RFC de contratista de la nómina?
        rfc_nom_clean = re.sub(r'[^A-Z0-9]', '', (r.rfc_contratista or '').upper())
        match_rfc = False
        if rfc_nom_clean:
            match_rfc = (rfc_nom_clean == rfc_clean_input or rfc_clean_input in rfc_nom_clean or rfc_nom_clean in rfc_clean_input)
        
        # 2. ¿Coincide el empleado con la lista del contrato?
        if _get_worker_contracts(n_clean, curp_clean, name_clean):
            recibos.append(r)
    
    rfc_clean_input = re.sub(r'[^A-Z0-9]', '', (contratista.rfc or '').upper())
    rp_principal_clean = re.sub(r'[^A-Z0-9]', '', (contratista.registro_patronal or '').upper())
    rps_adicionales = set(
        re.sub(r'[^A-Z0-9]', '', (r.registro_patronal or '').upper())
        for r in contratista.registros_patronales_adicionales.all()
    )
    rps_contratista = ({rp_principal_clean} | rps_adicionales) - {''}

    sua_data = {}
    ultimo_sdi_trabajador = {}
    ultimo_rp_trabajador = {}
    nombres = ["","Enero","Febrero","Marzo","Abril","Mayo","Junio","Julio","Agosto","Septiembre","Octubre","Noviembre","Diciembre"]
    for m in meses_filtro:
        imps = ImportacionSUA.objects.filter(
            empresa=empresa_actual,
            periodo__icontains=nombres[m].upper()
        ).filter(
            periodo__icontains=str(anio)
        )
        for imp in imps:
            rfc_imp_clean = re.sub(r'[^A-Z0-9]', '', (imp.rfc_empresa or '').upper())
            imp_rp_clean = re.sub(r'[^A-Z0-9]', '', (imp.registro_patronal or '').upper())

            match_contratista = False
            if rfc_clean_input and rfc_clean_input != "POR_DEFINIR":
                if rfc_clean_input == rfc_imp_clean or rfc_clean_input in rfc_imp_clean or rfc_imp_clean in rfc_clean_input:
                    match_contratista = True
            if not match_contratista and imp_rp_clean:
                if imp_rp_clean in rps_contratista:
                    match_contratista = True
            if not match_contratista and contratista.nombre_razon_social and imp.nombre_razon_social:
                if contratista.nombre_razon_social.strip().upper() in imp.nombre_razon_social.strip().upper():
                    match_contratista = True

            if not match_contratista:
                continue

            bim = (m+1)//2
            rp_imp_val = (imp.registro_patronal or '').strip()
            
            for ts in imp.trabajadores.all():
                tn = re.sub(r'[^0-9]','',ts.nss) if ts.nss else ""; tc = re.sub(r'[^A-Z0-9]','',(ts.rfc_curp or '').upper()); tm = (ts.nombre or "").strip().upper()
                
                sdi_val = ts.sdi
                last_known_sdi = None
                if tn and tn in ultimo_sdi_trabajador:
                    last_known_sdi = ultimo_sdi_trabajador[tn]
                elif tc and tc in ultimo_sdi_trabajador:
                    last_known_sdi = ultimo_sdi_trabajador[tc]
                elif tm and tm in ultimo_sdi_trabajador:
                    last_known_sdi = ultimo_sdi_trabajador[tm]
                
                if (not sdi_val or sdi_val == 0) and last_known_sdi:
                    sdi_val = last_known_sdi
                elif sdi_val and sdi_val > 0:
                    if tn: ultimo_sdi_trabajador[tn] = sdi_val
                    if tc: ultimo_sdi_trabajador[tc] = sdi_val
                    if tm: ultimo_sdi_trabajador[tm] = sdi_val
                
                if rp_imp_val:
                    if tn: ultimo_rp_trabajador[tn] = rp_imp_val
                    if tc: ultimo_rp_trabajador[tc] = rp_imp_val
                    if tm: ultimo_rp_trabajador[tm] = rp_imp_val

                inc_val = 0
                try:
                    inc_val = int(float(ts.incapacidades or 0))
                except:
                    pass
                
                for key_sua in [(tn, bim), (tc, bim), (tm, bim)]:
                    if not key_sua[0]:
                        continue
                    if key_sua not in sua_data:
                        sua_data[key_sua] = {'sdi': sdi_val, 'inc': 0, 'rp': rp_imp_val}
                    sua_data[key_sua]['inc'] += inc_val
                    if sdi_val and sdi_val > 0:
                        sua_data[key_sua]['sdi'] = sdi_val
                    if rp_imp_val:
                        sua_data[key_sua]['rp'] = rp_imp_val



    headers = ["Cuatrimestre que se declara", "Año que se declara", "Bimestre", "Registro Federal de Contribuyente del sujeto obligado", "Numero de contrato", "Registro Patronal ante el IMSS", "Numero de Seguro Social del trabajador", "Calle (centro del trabajo)", "Numero exterior (centro del trabajo)", "Numero interior (centro de trabajo)", "Colonia (centro de trabajo)", "Codigo Postal (centro de trabajo)", "Municipio o Alcaldia (centro de trabajo)", "Entidad federativa (centro de trabajo)", "Monto Percepciones variables", "Monto Percepciones fijas", "Dias de Incapacidad", "Percepciones no integrables al SBA", "Salario no excedente (VSM)"]
    
    CONCEPTOS_SAT = {
        "001": "Sueldos y Salarios",
        "002": "Aguinaldo",
        "003": "PTU",
        "004": "Reembolso Gastos Medicos",
        "005": "Fondo de Ahorro",
        "006": "Caja de ahorro",
        "009": "Contribuciones Cargo Trabajador",
        "010": "Premios puntualidad",
        "011": "Prima Seguro de vida",
        "012": "Seguro Gastos Medicos Mayores",
        "013": "Cuotas Sindicales",
        "014": "Subsidios incapacidad",
        "015": "Becas",
        "019": "Horas extra",
        "020": "Prima dominical",
        "021": "Prima vacacional",
        "022": "Prima antiguedad",
        "023": "Pagos separacion",
        "024": "Seguro retiro",
        "025": "Indemnizaciones",
        "026": "Reembolso funeral",
        "027": "Seguridad social patronal",
        "028": "Comisiones",
        "029": "Vales despensa",
        "030": "Vales restaurante",
        "031": "Vales gasolina",
        "032": "Vales ropa",
        "033": "Ayuda renta",
        "034": "Ayuda utiles",
        "035": "Ayuda anteojos",
        "036": "Ayuda transporte",
        "037": "Ayuda funeral",
        "038": "Otros ingresos salarios",
        "039": "Jubilaciones retiro",
        "044": "Jubilaciones parcialidades",
        "045": "Ingresos acciones",
        "046": "Ingresos asimilados",
        "047": "Alimentacion",
        "048": "Habitacion",
        "049": "Premios asistencia",
        "050": "Viaticos",
        "051": "Jubilacion parcialidades extre",
        "052": "Jubilacion parcialidades laudo",
        "053": "Jubilacion exhibicion laudo",
        "054": "Dias descanso laborados",
        "055": "Dias descanso obligatorios",
        "056": "Prevision social",
        "057": "Premios concursos"
    }

    # Ordenar los recibos cronológicamente para aplicar límites acumulativos mensuales en orden
    def get_pago_date(rc):
        return rc.fecha_pago or rc.fecha_final_pago or rc.fecha_inicial_pago or datetime.date.min
    recibos_sorted = list(recibos)
    recibos_sorted.sort(key=get_pago_date)

    grouped_data = {}
    detalle_rows = []
    monthly_exento_used = {}
    
    for r in recibos_sorted:
        n = re.sub(r'[^0-9]','',r.nss or '')
        curp = re.sub(r'[^A-Z0-9]','',(r.curp or '').upper())
        name = (r.nombre or '').strip().upper()
        f_ref = r.fecha_pago or r.fecha_final_pago or r.fecha_inicial_pago
        if not f_ref:
            continue
        bim = (f_ref.month + 1) // 2
        
        # Clave única del trabajador en este bimestre
        worker_key = n if n else (curp if curp else name)
        if not worker_key:
            continue
            
        key = (worker_key, bim)
        per = r.total_percepciones
        
        if key not in grouped_data:
            contrato_folio_str, ben = _resolve_contrato_folio_and_ben(n, curp, name, bim)
            s = sua_data.get((n, bim)) or sua_data.get((curp, bim)) or sua_data.get((name, bim)) or {'sdi': Decimal('0.00'), 'inc': 0, 'rp': ''}
            
            sdi_val = s['sdi']
            if not sdi_val or sdi_val == 0:
                # 1. Fallback to last known non-zero SDI in this cuatrimestre
                last_known = None
                if n and n in ultimo_sdi_trabajador:
                    last_known = ultimo_sdi_trabajador[n]
                elif curp and curp in ultimo_sdi_trabajador:
                    last_known = ultimo_sdi_trabajador[curp]
                elif name and name in ultimo_sdi_trabajador:
                    last_known = ultimo_sdi_trabajador[name]
                
                if last_known and last_known > 0:
                    sdi_val = last_known
                else:
                    # 2. Fallback to employee profile SDI
                    empleado = None
                    if n: empleado = Empleado.objects.filter(empresa=empresa_actual, nss=n).first()
                    if not empleado and curp: empleado = Empleado.objects.filter(empresa=empresa_actual, curp=curp).first()
                    
                    if empleado and empleado.sdi and empleado.sdi > 0:
                        sdi_val = empleado.sdi
                    
                    if (not sdi_val or sdi_val == 0) and r.sdi and r.sdi > 0:
                        sdi_val = r.sdi
            
            # Obtener Registro Patronal específico del trabajador en el SUA
            rp_trabajador = s.get('rp')
            if not rp_trabajador:
                if n and n in ultimo_rp_trabajador:
                    rp_trabajador = ultimo_rp_trabajador[n]
                elif curp and curp in ultimo_rp_trabajador:
                    rp_trabajador = ultimo_rp_trabajador[curp]
                elif name and name in ultimo_rp_trabajador:
                    rp_trabajador = ultimo_rp_trabajador[name]
            if not rp_trabajador:
                rp_trabajador = contratista.registro_patronal or ''

            rp_clean = re.sub(r'[^A-Z0-9]', '', (rp_trabajador or '').upper())

            nss_fmt = str(n or r.nss or '').strip()
            if nss_fmt.isdigit() and len(nss_fmt) <= 11 and len(nss_fmt) > 0:
                nss_fmt = nss_fmt.zfill(11)

            cp_fmt = str((ben.cp if ben else '') or '').strip()
            if cp_fmt.isdigit() and len(cp_fmt) <= 5 and len(cp_fmt) > 0:
                cp_fmt = cp_fmt.zfill(5)

            grouped_data[key] = {
                'cuat': cuat,
                'anio': anio,
                'bim': bim,
                'contratista_rfc': contratista.rfc,
                'contrato_folio': contrato_folio_str,
                'registro_patronal': rp_clean,
                'nss': nss_fmt,
                'calle': ben.calle if ben else '',
                'num_ext': ben.num_ext if ben else '',
                'num_int': ben.num_int if ben else '',
                'colonia': ben.colonia if ben else '',
                'cp': cp_fmt,
                'municipio': ben.municipio_alcaldia if ben else '',
                'entidad': ben.entidad_federativa if ben else '',
                'percepciones_variables': Decimal('0.00'),
                'percepciones_fijas': Decimal('0.00'),
                'percepciones_no_integrables': Decimal('0.00'),
                'incapacidades': s['inc'],
                'sdi': sdi_val
            }
            
        # Calcular percepciones fijas y variables para esta nómina
        variables_codes = {'019', '020', '028', '038', '054', '056'}
        per_var = Decimal('0.00')
        per_fij = Decimal('0.00')
        per_no_int = Decimal('0.00')
        
        # Obtener el SDI/SBC resuelto para el cálculo del límite del periodo
        sdi_val = grouped_data[key]['sdi']
        limit_sbc = Decimal('0.10') * sdi_val * Decimal(str(r.dias_pagados or 0))
        
        # Calcular el límite de vales de despensa mensual (no prorrateado por días del recibo)
        import calendar
        uma_val = Decimal(str(empresa_actual.uma or '117.31'))
        month_key = (worker_key, f_ref.year, f_ref.month)
        if month_key not in monthly_exento_used:
            monthly_exento_used[month_key] = Decimal('0.00')
        days_in_month = calendar.monthrange(f_ref.year, f_ref.month)[1]
        limit_uma = Decimal('0.40') * uma_val * Decimal(str(days_in_month))
        
        con_folio = grouped_data[key]['contrato_folio']
        periodo_str = r.fecha_pago.strftime('%d/%m/%Y') if r.fecha_pago else (r.fecha_final_pago.strftime('%d/%m/%Y') if r.fecha_final_pago else '')
        nom_ref = f"{r.serie or ''} {r.folio or ''}".strip() or str(r.id)

        if r.percepciones_detalladas:
            for code, values in r.percepciones_detalladas.items():
                code_norm = code.strip().zfill(3)
                g_val = Decimal(str(values.get('gravado', 0) or 0))
                e_val = Decimal(str(values.get('exento', 0) or 0))
                total_code = g_val + e_val
                
                v_contrib = Decimal('0.00')
                f_contrib = Decimal('0.00')
                no_int_contrib = Decimal('0.00')
                clasif = ""
                
                if code_norm == '029':
                    remaining_limit = max(Decimal('0.00'), limit_uma - monthly_exento_used[month_key])
                    if total_code > remaining_limit:
                        v_contrib = total_code - remaining_limit
                        no_int_contrib = remaining_limit
                        monthly_exento_used[month_key] += remaining_limit
                        clasif = "Variable (Excedente UMA del mes)"
                    else:
                        no_int_contrib = total_code
                        monthly_exento_used[month_key] += total_code
                        clasif = "No Integrable (Dentro de UMA del mes)"
                elif code_norm == '003':  # PTU
                    pago_fecha = r.fecha_pago or r.fecha_final_pago
                    fuera_de_plazo = True
                    if pago_fecha and pago_fecha.month in [4, 5]:
                        fuera_de_plazo = False
                    
                    if fuera_de_plazo:
                        v_contrib = total_code
                        no_int_contrib = Decimal('0.00')
                        clasif = "Variable (PTU fuera de plazo)"
                    else:
                        limite_ptu = Decimal('90.00') * sdi_val
                        if total_code > limite_ptu:
                            v_contrib = total_code - limite_ptu
                            no_int_contrib = limite_ptu
                            clasif = "Variable (PTU excede 3 meses)"
                        else:
                            v_contrib = Decimal('0.00')
                            no_int_contrib = total_code
                            clasif = "No Integrable (PTU dentro de límite)"
                elif code_norm == '005':  # Fondo de Ahorro
                    ahorro_excedido = getattr(r, 'retiros_ahorro_excedido', False)
                    if ahorro_excedido:
                        v_contrib = total_code
                        no_int_contrib = Decimal('0.00')
                        clasif = "Variable (Fondo Ahorro >2 retiros)"
                    else:
                        ded_dict = r.deducciones_detalladas or {}
                        ded_ahorro = Decimal(str(ded_dict.get('005', {}).get('importe', 0) or 0))
                        
                        if total_code > ded_ahorro:
                            v_contrib = total_code - ded_ahorro
                            no_int_contrib = ded_ahorro
                            clasif = "Variable (Exceso aportación patrón)"
                        else:
                            v_contrib = Decimal('0.00')
                            no_int_contrib = total_code
                            clasif = "No Integrable (Fondo Ahorro)"
                elif code_norm == '047':  # Alimentación
                    ded_dict = r.deducciones_detalladas or {}
                    ded_alimentacion = Decimal(str(ded_dict.get('007', {}).get('importe', 0) or 0))
                    descuento_min = Decimal('0.20') * uma_val * Decimal(str(r.dias_pagados or 30))
                    
                    if ded_alimentacion >= descuento_min:
                        v_contrib = Decimal('0.00')
                        f_contrib = Decimal('0.00')
                        no_int_contrib = total_code
                        clasif = "No Integrable (Alimentación >=20% UMA)"
                    else:
                        v_contrib = Decimal('0.00')
                        f_contrib = total_code
                        no_int_contrib = Decimal('0.00')
                        clasif = "Fijo (Alimentación integra)"
                elif code_norm in {'010', '049'}:
                    if total_code > limit_sbc:
                        v_contrib = total_code
                        clasif = "Variable (Excede 10% SBC)"
                    else:
                        f_contrib = total_code
                        clasif = "Fijo (Dentro de 10% SBC)"
                elif code_norm in variables_codes:
                    v_contrib = total_code
                    clasif = "Variable (SAT Variable)"
                else:
                    f_contrib = total_code
                    clasif = "Fijo (SAT Fijo)"
                
                per_var += v_contrib
                per_fij += f_contrib
                per_no_int += no_int_contrib
                
                nss_det = str(r.nss or n or '').strip()
                if nss_det.isdigit() and len(nss_det) <= 11 and len(nss_det) > 0:
                    nss_det = nss_det.zfill(11)

                detalle_rows.append([
                    bim, nss_det, r.nombre, con_folio, nom_ref, periodo_str, float(r.dias_pagados or 0),
                    code_norm, CONCEPTOS_SAT.get(code_norm, "Concepto no especificado"),
                    float(g_val), float(e_val), float(total_code), clasif, float(f_contrib), float(v_contrib), float(no_int_contrib)
                ])
        else:
            legacy_total = (r.vacaciones_exento or 0) + (r.vacaciones_dignas_exento or 0) + (r.aguinaldo_exento or 0) + \
                           (r.sueldo_gravado or 0) + (r.vacaciones_gravado or 0) + (r.vacaciones_dignas_gravado or 0) + \
                           (r.aguinaldo_gravado or 0)
            per_fij = Decimal(str(legacy_total))
            nss_det = str(r.nss or n or '').strip()
            if nss_det.isdigit() and len(nss_det) <= 11 and len(nss_det) > 0:
                nss_det = nss_det.zfill(11)

            detalle_rows.append([
                bim, nss_det, r.nombre, con_folio, nom_ref, periodo_str, float(r.dias_pagados or 0),
                "LEG", "Sueldos y Vacaciones (Legacy)",
                float(r.sueldo_gravado or 0), 
                float((r.vacaciones_exento or 0) + (r.vacaciones_dignas_exento or 0) + (r.aguinaldo_exento or 0)),
                float(legacy_total), "Fijo (Legacy)", float(legacy_total), 0.0, 0.0
            ])

        grouped_data[key]['percepciones_variables'] += per_var
        grouped_data[key]['percepciones_fijas'] += per_fij
        grouped_data[key]['percepciones_no_integrables'] += per_no_int

    data_rows = []
    for key in sorted(grouped_data.keys(), key=lambda x: (x[1], x[0])):
        d = grouped_data[key]
        if incluir_var:
            per_var_rounded = int(Decimal(d['percepciones_variables']).quantize(Decimal('1'), ROUND_HALF_UP))
        else:
            per_var_rounded = 0
            
        per_fij_rounded = int(Decimal(d['percepciones_fijas']).quantize(Decimal('1'), ROUND_HALF_UP))
        per_no_int_rounded = int(Decimal(d['percepciones_no_integrables']).quantize(Decimal('1'), ROUND_HALF_UP))

        nss_val = str(d['nss'] or '').strip()
        if nss_val.isdigit() and len(nss_val) <= 11 and len(nss_val) > 0:
            nss_val = nss_val.zfill(11)

        cp_val = str(d['cp'] or '').strip()
        if cp_val.isdigit() and len(cp_val) <= 5 and len(cp_val) > 0:
            cp_val = cp_val.zfill(5)

        data_rows.append([
            d['cuat'], d['anio'], d['bim'], str(d['contratista_rfc'] or ''), str(d['contrato_folio'] or ''),
            str(d['registro_patronal'] or ''), nss_val, str(d['calle'] or ''), str(d['num_ext'] or ''), str(d['num_int'] or ''),
            str(d['colonia'] or ''), cp_val, str(d['municipio'] or ''), str(d['entidad'] or ''), 
            per_var_rounded, per_fij_rounded, d['incapacidades'], per_no_int_rounded, d['sdi']
        ])

    def contract_sort_key(item):
        folio = str(item[4] or '').strip()
        bim = item[2]
        nss = str(item[6] or '').strip()
        if not folio or folio.upper() == "S/F":
            c_key = (2, 0, "")
        else:
            try:
                c_key = (0, int(folio), "")
            except ValueError:
                match = re.search(r'\d+', folio)
                if match:
                    c_key = (1, int(match.group()), folio)
                else:
                    c_key = (1, 0, folio)
        return (c_key, bim, nss)

    data_rows.sort(key=contract_sort_key)

    def detalle_sort_key(item):
        folio = str(item[3] or '').strip()
        bim = item[0]
        nss = str(item[1] or '').strip()
        if not folio or folio.upper() == "S/F":
            c_key = (2, 0, "")
        else:
            try:
                c_key = (0, int(folio), "")
            except ValueError:
                match = re.search(r'\d+', folio)
                if match:
                    c_key = (1, int(match.group()), folio)
                else:
                    c_key = (1, 0, folio)
        return (c_key, bim, nss)

    detalle_rows.sort(key=detalle_sort_key)

    if formato == 'csv':
        resp = HttpResponse(content_type='text/csv'); resp['Content-Disposition'] = f'attachment; filename="Layout-detalle-trabajadores_{contratista.rfc}.csv"'; resp.write(u'\ufeff'.encode('utf8')); w = csv.writer(resp); w.writerow(headers); w.writerows(data_rows); return resp
    else:
        wb = openpyxl.Workbook(); ws = wb.active; ws.title = "Layout-detalle-trabajadores"
        from openpyxl.styles import Alignment, Font, PatternFill, Border, Side
        fb = PatternFill(start_color="00b8b9", end_color="00b8b9", fill_type="solid"); fg = PatternFill(start_color="D9D9D9", end_color="D9D9D9", fill_type="solid"); fl = PatternFill(start_color="F2F2F2", end_color="F2F2F2", fill_type="solid"); br = Border(left=Side(style='thin', color="B2B2B2"), right=Side(style='thin', color="B2B2B2"), top=Side(style='thin', color="B2B2B2"), bottom=Side(style='thin', color="B2B2B2"))
        ws.merge_cells('A1:N1'); ws['A1'] = "d-Informacion de los trabajadores"; ws.merge_cells('O1:S1'); ws['O1'] = "e-Determinacion del salario base de aportacion"
        for c in range(1, 20): cl = ws.cell(row=1, column=c); cl.fill = fb; cl.font = Font(bold=True, color="FFFFFF"); cl.alignment = Alignment(horizontal="center"); cl.border = br
        ws.merge_cells('A2:C2'); ws['A2'] = "Periodo"; ws.merge_cells('D2:N2'); ws['D2'] = "a-Identificacion"; ws.merge_cells('O2:S2'); ws['O2'] = "a-Percepciones por bimestre"
        for c in range(1, 20): cl = ws.cell(row=2, column=c); cl.fill = fg; cl.font = Font(bold=True); cl.alignment = Alignment(horizontal="center"); cl.border = br
        for i, h in enumerate(headers, 1): cl = ws.cell(row=3, column=i); cl.value = h; cl.font = Font(bold=True); cl.fill = fl; cl.alignment = Alignment(horizontal="center"); cl.border = br
        for r_i, rd in enumerate(data_rows, 4):
            for c_i, v in enumerate(rd, 1):
                cl = ws.cell(row=r_i, column=c_i, value=v)
                if c_i == 19:
                    cl.number_format = '#,##0.00'
                elif c_i in [4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14]:
                    cl.number_format = '@'
                cl.border = br
        for i in range(1, 20): ws.column_dimensions[openpyxl.utils.get_column_letter(i)].width = 22
        
        # --- NUEVA HOJA EXTRA: DETALLE ---
        ws_det = wb.create_sheet(title="Detalle")
        headers_det = [
            "Bimestre", "NSS del Trabajador", "Nombre del Trabajador", "Folio de Contrato", 
            "Ref Nómina", "Periodo Pago", "Días Pagados", "Código SAT", "Concepto SAT", 
            "Importe Gravado", "Importe Exento", "Importe Total", "Clasificación", 
            "Monto Fijo Integrado", "Monto Variable Integrado", "Monto No Integrable"
        ]
        
        for col_idx, h in enumerate(headers_det, 1):
            cl = ws_det.cell(row=1, column=col_idx, value=h)
            cl.fill = fb; cl.font = Font(bold=True, color="FFFFFF"); cl.alignment = Alignment(horizontal="center"); cl.border = br
            
        for row_idx, rd in enumerate(detalle_rows, 2):
            for col_idx, v in enumerate(rd, 1):
                cl = ws_det.cell(row=row_idx, column=col_idx, value=v)
                cl.border = br
                if col_idx in [10, 11, 12, 14, 15, 16]:
                    cl.number_format = '$#,##0.00'
                elif col_idx == 7:
                    cl.number_format = '0.0'
                elif col_idx in [1, 8]:
                    cl.alignment = Alignment(horizontal="center")
                if col_idx in [2, 4, 5, 8]:
                    cl.number_format = '@'
                    
        for col_idx in range(1, len(headers_det) + 1):
            ws_det.column_dimensions[openpyxl.utils.get_column_letter(col_idx)].width = 22
            
        resp = HttpResponse(content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'); resp['Content-Disposition'] = f'attachment; filename="Layout-detalle-trabajadores_{contratista.rfc}.xlsx"'; wb.save(resp); return resp
