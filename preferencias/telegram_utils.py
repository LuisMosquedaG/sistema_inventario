import html
import json
import logging
import threading
import urllib.error
import urllib.parse
import urllib.request

logger = logging.getLogger(__name__)


def _telegram_api_call(bot_token, method, payload=None, timeout=8):
    """
    Realiza una petición HTTPS a la API oficial de Telegram Bot usando librería estándar.
    Retorna (ok: bool, data: dict | None, error: str | None).
    """
    token = (bot_token or '').strip()
    if not token:
        return False, None, 'No se ha configurado el Token del Bot de Telegram.'

    url = f"https://api.telegram.org/bot{token}/{method}"
    try:
        if payload is not None:
            encoded = json.dumps(payload).encode('utf-8')
            req = urllib.request.Request(
                url,
                data=encoded,
                headers={'Content-Type': 'application/json'},
                method='POST'
            )
        else:
            req = urllib.request.Request(url, method='GET')

        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode('utf-8', errors='replace')
            body = json.loads(raw)
            if body.get('ok'):
                return True, body.get('result'), None
            return False, None, body.get('description') or 'Error desconocido de Telegram.'
    except urllib.error.HTTPError as e:
        try:
            err_body = json.loads(e.read().decode('utf-8', errors='replace'))
            desc = err_body.get('description') or f'HTTP {e.code}'
        except Exception:
            desc = f'HTTP {e.code}: {e.reason}'
        return False, None, desc
    except Exception as e:
        return False, None, str(e)


def verificar_bot_telegram(bot_token):
    """Consulta getMe para validar el token y obtener el @username y nombre del bot."""
    ok, result, err = _telegram_api_call(bot_token, 'getMe')
    if not ok:
        return False, None, err
    return True, {
        'id': result.get('id'),
        'username': result.get('username') or '',
        'first_name': result.get('first_name') or '',
    }, None


def obtener_chats_recientes_telegram(bot_token):
    """
    Consulta getUpdates del bot para detectar chats recientes de usuarios que enviaron /start.
    Retorna una lista deduplicada de chats ordenados del más reciente al más antiguo.
    """
    ok, updates, err = _telegram_api_call(bot_token, 'getUpdates', {'limit': 50, 'timeout': 0})
    if not ok:
        return False, [], err

    chats_vistos = {}
    for upd in (updates or []):
        msg = upd.get('message') or upd.get('edited_message') or upd.get('channel_post') or {}
        chat = msg.get('chat') or {}
        chat_id = chat.get('id')
        if chat_id is None:
            continue
        chat_id_str = str(chat_id)
        tipo = chat.get('type', 'private')
        if tipo == 'private':
            nombre = f"{chat.get('first_name', '')} {chat.get('last_name', '')}".strip() or 'Usuario Telegram'
        else:
            nombre = chat.get('title') or f"Grupo ({tipo})"
        username = chat.get('username') or ''
        chats_vistos[chat_id_str] = {
            'chat_id': chat_id_str,
            'nombre': nombre,
            'username': f"@{username}" if username else '',
            'tipo': tipo,
            'date': msg.get('date') or 0,
        }

    chats_ordenados = sorted(chats_vistos.values(), key=lambda x: x['date'], reverse=True)
    return True, chats_ordenados, None


def enviar_mensaje_telegram(bot_token, chat_id, texto_html, timeout=8):
    """Envía un mensaje formateado en HTML a un chat_id mediante el bot indicado."""
    cid = str(chat_id or '').strip()
    if not cid:
        return False, 'Chat ID vacío.'
    ok, _, err = _telegram_api_call(
        bot_token,
        'sendMessage',
        {
            'chat_id': cid,
            'text': texto_html,
            'parse_mode': 'HTML',
            'disable_web_page_preview': True,
        },
        timeout=timeout
    )
    return ok, err


def construir_mensaje_pedido_ecommerce(
    folio,
    empresa_nombre,
    sucursal_nombre,
    cliente_nombre,
    cliente_telefono,
    fecha_recoleccion,
    items_resumen,
    total_pedido,
    comentarios='',
    lista_precio_nombre=''
):
    """Construye el texto HTML del pedido de E-commerce para Telegram."""
    e = html.escape
    lineas = [
        f"🛍️ <b>Nuevo Pedido E-commerce</b>",
        f"📋 <b>Folio:</b> <code>{e(str(folio))}</code>",
    ]
    if sucursal_nombre:
        lineas.append(f"🏢 <b>Sucursal:</b> {e(str(sucursal_nombre))}")
    lineas.append(f"👤 <b>Cliente:</b> {e(str(cliente_nombre))}")
    lineas.append(f"📱 <b>Teléfono:</b> {e(str(cliente_telefono))}")
    if fecha_recoleccion:
        lineas.append(f"📅 <b>Recolección:</b> {e(str(fecha_recoleccion))}")
    if lista_precio_nombre:
        lineas.append(f"🏷️ <b>Lista de precios:</b> {e(str(lista_precio_nombre))}")

    lineas.append("")
    lineas.append("📦 <b>Artículos:</b>")
    for item in (items_resumen or []):
        cant_val = item.get('cantidad', 0)
        try:
            cant_f = float(cant_val)
            cant_str = str(int(cant_f)) if cant_f.is_integer() else f"{cant_f:.2f}"
        except Exception:
            cant_str = str(cant_val)
        nom = e(str(item.get('nombre', '')))
        sub = float(item.get('subtotal', 0) or 0)
        lineas.append(f"• {cant_str}x {nom} — ${sub:,.2f}")

    lineas.append("")
    lineas.append(f"💰 <b>Total:</b> ${float(total_pedido or 0):,.2f} MXN")

    if comentarios:
        lineas.append("")
        lineas.append(f"💬 <b>Comentarios:</b>\n{e(str(comentarios))}")

    return "\n".join(lineas)


def obtener_chat_ids_destino_ecommerce(empresa, sucursal=None):
    """
    Obtiene los chat_id únicos de los usuarios activos de la empresa que tienen Telegram activado
    para E-commerce y acceso a la sucursal del pedido.
    - Si el usuario tiene sucursales asignadas en AsignacionSucursalUsuario, solo recibe pedidos
      de sus sucursales asignadas.
    - Si el usuario no tiene restricciones de sucursal configuradas, recibe de cualquier sucursal.
    """
    from .models import UsuarioTelegram, AsignacionSucursalUsuario

    configs = UsuarioTelegram.objects.select_related('usuario').filter(
        activo=True,
        usuario__is_active=True,
        usuario__username__iendswith=f"@{empresa.subdominio}"
    ).exclude(chat_id__isnull=True).exclude(chat_id='')

    chat_ids = []
    vistos = set()

    for cfg in configs:
        cid = (cfg.chat_id or '').strip()
        if not cid or cid in vistos:
            continue

        if sucursal is not None:
            asignadas = AsignacionSucursalUsuario.objects.filter(
                usuario=cfg.usuario,
                sucursal__empresa=empresa
            )
            if asignadas.exists() and not asignadas.filter(sucursal=sucursal).exists():
                continue

        vistos.add(cid)
        chat_ids.append(cid)

    return chat_ids


def notificar_pedido_ecommerce_telegram(
    empresa,
    sucursal,
    folio,
    cliente_nombre,
    cliente_telefono,
    fecha_recoleccion,
    items_resumen,
    total_pedido,
    comentarios='',
    lista_precio_nombre='',
    async_send=True
):
    """
    Envía el resumen del pedido de E-commerce por Telegram a todos los usuarios habilitados
    correspondientes a la sucursal del pedido. No lanza excepciones para no afectar el checkout.
    """
    try:
        from .models import ConfiguracionEcommerce
        config_ecom = ConfiguracionEcommerce.objects.filter(empresa=empresa).first()
        bot_token = (config_ecom.telegram_bot_token or '').strip() if config_ecom else ''
        if not bot_token:
            return 0

        chat_ids = obtener_chat_ids_destino_ecommerce(empresa, sucursal=sucursal)
        if not chat_ids:
            return 0

        mensaje = construir_mensaje_pedido_ecommerce(
            folio=folio,
            empresa_nombre=empresa.nombre,
            sucursal_nombre=sucursal.nombre if sucursal else '',
            cliente_nombre=cliente_nombre,
            cliente_telefono=cliente_telefono,
            fecha_recoleccion=fecha_recoleccion,
            items_resumen=items_resumen,
            total_pedido=total_pedido,
            comentarios=comentarios,
            lista_precio_nombre=lista_precio_nombre,
        )

        def _dispatch():
            for cid in chat_ids:
                ok, err = enviar_mensaje_telegram(bot_token, cid, mensaje)
                if not ok:
                    logger.warning("Telegram Ecommerce fallo para chat_id=%s folio=%s: %s", cid, folio, err)

        if async_send:
            t = threading.Thread(target=_dispatch, daemon=True)
            t.start()
        else:
            _dispatch()

        return len(chat_ids)
    except Exception as exc:
        logger.exception("Error inesperado notificando pedido E-commerce por Telegram: %s", exc)
        return 0
