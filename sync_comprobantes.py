"""
sync_comprobantes.py
--------------------
Descarga comprobantes recibidos Y emitidos de ARCA (via Afip SDK)
y los sincroniza en un Google Sheet con:
  - "Emitidos"   : todos los clientes en una sola pestaña
  - "Recibidos"  : todos los clientes en una sola pestaña

El resumen de IVA se calcula con fórmulas directamente en el Sheet.

Variables de entorno requeridas (GitHub Secrets):
  - AFIPSDK_TOKEN      : access token de Afip SDK
  - GOOGLE_CREDENTIALS : contenido del JSON de la service account de Google
  - SPREADSHEET_ID     : ID del Google Sheet destino
  - CLIENTS_JSON       : JSON con los datos de clientes
  - DAYS_BACK          : días hacia atrás a consultar (recomendado: 6)

Formato de CLIENTS_JSON:
[
  {
    "nombre": "Alcortapipol SRL",
    "username": "20310889475",
    "password": "clave123",
    "entities": [
      {"cuit": "30718439406", "nombre": "Alcortapipol SRL"}
    ]
  },
  {
    "nombre": "Obrador Florida",
    "username": "23234071344",
    "password": "clave456"
  }
]
"""

import os
import sys
import json
import time
import smtplib
import requests
from email.message import EmailMessage
from datetime import date, datetime, timedelta, timezone
import gspread
from google.oauth2.service_account import Credentials

# ─── Constantes ───────────────────────────────────────────────────────────────

AFIPSDK_BASE  = "https://app.afipsdk.com/api/v1"
POLL_INTERVAL = 5
MAX_WAIT      = 300
MAX_RETRIES   = 3
RETRY_WAIT    = 15
CHUNK_DAYS    = 15

CURRENCY_FIELDS = {
    "Imp. Neto Gravado IVA 0%",
    "Imp. Neto Gravado IVA 2,5%",
    "Imp. Neto Gravado IVA 5%",
    "Imp. Neto Gravado IVA 10,5%",
    "Imp. Neto Gravado IVA 21%",
    "Imp. Neto Gravado IVA 27%",
    "Imp. Neto Gravado Total",
    "IVA 2,5%",
    "IVA 5%",
    "IVA 10,5%",
    "IVA 21%",
    "IVA 27%",
    "Total IVA",
    "Imp. Neto No Gravado",
    "Imp. Op. Exentas",
    "Otros Tributos",
    "Imp. Total",
}

COLUMNS = [
    "Razón Social",
    "Fecha de Emisión",
    "Tipo de Comprobante",
    "Punto de Venta",
    "Número Desde",
    "Número Hasta",
    "Cód. Autorización",
    "Tipo Doc. Emisor",
    "Nro. Doc. Emisor",
    "Denominación Emisor",
    "Tipo Doc. Receptor",
    "Nro. Doc. Receptor",
    "Moneda",
    "Tipo Cambio",
    "Imp. Neto Gravado IVA 0%",
    "Imp. Neto Gravado IVA 2,5%",
    "IVA 2,5%",
    "Imp. Neto Gravado IVA 5%",
    "IVA 5%",
    "Imp. Neto Gravado IVA 10,5%",
    "IVA 10,5%",
    "Imp. Neto Gravado IVA 21%",
    "IVA 21%",
    "Imp. Neto Gravado IVA 27%",
    "IVA 27%",
    "Imp. Neto Gravado Total",
    "Imp. Neto No Gravado",
    "Imp. Op. Exentas",
    "Otros Tributos",
    "Total IVA",
    "Imp. Total",
]

# ─── Helpers ──────────────────────────────────────────────────────────────────

def parse_amount(value) -> float:
    s = str(value).strip()
    if s in ("", "-", "0"):
        return 0.0
    cleaned = s.replace(".", "").replace(",", ".")
    try:
        return float(cleaned)
    except ValueError:
        return 0.0


def format_row(comp: dict, razon_social: str) -> list:
    row = [razon_social]
    for col in COLUMNS[1:]:
        val = comp.get(col, "")
        if col in CURRENCY_FIELDS:
            row.append(parse_amount(val))
        else:
            row.append(val if val is not None else "")
    return row


# Margen a cada lado del rango pedido. Cubre el borde de un chunk y cualquier
# diferencia de zona horaria; NO alcanza para tapar una respuesta de otro año.
MARGEN_RANGO_DIAS = 2


def _parse_fecha_arca(valor) -> "date | None":
    """La fecha de un comprobante, o None si no se puede leer."""
    txt = str(valor or "").strip()
    if not txt:
        return None
    for fmt in ("%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y"):
        try:
            return datetime.strptime(txt, fmt).date()
        except ValueError:
            continue
    return None


def filtrar_por_rango(comprobantes, desde: date, hasta: date,
                      margen_dias: int = MARGEN_RANGO_DIAS):
    """
    Separa lo que de verdad cae en el rango que se pidió.

    Devuelve (dentro, fuera, sin_fecha).

    POR QUÉ EXISTE: el 23/12/2026, estrenando un proyecto nuevo de Afip SDK, la
    API contestó siempre los mismos 2 comprobantes de ejemplo (02/08/2023 y
    09/10/2023, mismo CAE e importe) para los 10 clientes y para las dos
    pestañas, ignorando el `fechaEmision` del pedido. El bot los escribió sin
    chistar: 40 filas falsas en el Sheet y 16 en la app.

    Pedimos un rango, así que podemos comprobar que lo que vuelve esté adentro.
    Es la regla de siempre: lo que se puede verificar de este lado se verifica
    antes de escribir.

    Una fecha ilegible NO se descarta: se devuelve aparte y pasa igual. Perder
    un comprobante fiscal real es peor que escribir uno con la fecha rara, que
    además se ve.
    """
    lim_desde = desde - timedelta(days=margen_dias)
    lim_hasta = hasta + timedelta(days=margen_dias)
    dentro, fuera, sin_fecha = [], [], []
    for comp in comprobantes:
        f = _parse_fecha_arca(comp.get("Fecha de Emisión"))
        if f is None:
            sin_fecha.append(comp)
            dentro.append(comp)
        elif lim_desde <= f <= lim_hasta:
            dentro.append(comp)
        else:
            fuera.append(comp)
    return dentro, fuera, sin_fecha


def date_chunks(fecha_desde: date, fecha_hasta: date, chunk_days: int):
    current = fecha_desde
    while current <= fecha_hasta:
        end = min(current + timedelta(days=chunk_days - 1), fecha_hasta)
        yield current, end
        current = end + timedelta(days=1)


# ─── Afip SDK ─────────────────────────────────────────────────────────────────

def create_automation(token, cuit, username, password, desde_str, hasta_str, tipo):
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    payload = {
        "automation": "mis-comprobantes",
        "params": {
            "cuit": cuit,
            "username": username,
            "password": password,
            "filters": {
                "t": tipo,
                "fechaEmision": f"{desde_str} - {hasta_str}",
            },
        },
    }
    resp = requests.post(f"{AFIPSDK_BASE}/automations", json=payload,
                         headers=headers, timeout=30)
    resp.raise_for_status()
    return resp.json()["id"]


def poll_automation(token, automation_id):
    headers = {"Authorization": f"Bearer {token}"}
    elapsed = 0
    while elapsed < MAX_WAIT:
        time.sleep(POLL_INTERVAL)
        elapsed += POLL_INTERVAL
        resp = requests.get(f"{AFIPSDK_BASE}/automations/{automation_id}",
                            headers=headers, timeout=30)
        if not resp.ok:
            print(f"    ⚠ AFIP SDK {resp.status_code}: {resp.text[:500]}")
        resp.raise_for_status()
        data = resp.json()
        status = data.get("status")
        if status == "complete":
            return data.get("data", [])
        elif status == "error":
            msg = data.get("data", {}).get("message", "Error desconocido")
            raise RuntimeError(f"Error ARCA: {msg}")
    raise TimeoutError(f"Timeout esperando {automation_id}")


def fetch_with_retry(token, cuit, username, password, desde_str, hasta_str, tipo):
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            print(f"  → {tipo} | {desde_str} - {hasta_str} (intento {attempt})")
            aid = create_automation(token, cuit, username, password,
                                    desde_str, hasta_str, tipo)
            result = poll_automation(token, aid)
            print(f"    ✓ {len(result)} comprobante(s)")
            return result
        except requests.exceptions.HTTPError as e:
            if e.response is not None and e.response.status_code == 500:
                print(f"    ⚠ Error 500 (intento {attempt}/{MAX_RETRIES})")
                if attempt < MAX_RETRIES:
                    time.sleep(RETRY_WAIT)
                else:
                    raise RuntimeError(f"Falló tras {MAX_RETRIES} intentos: {e}")
            else:
                raise
    return []


def fetch_chunked(token, cuit, username, password, fecha_desde, fecha_hasta, tipo):
    """
    Trae los comprobantes del rango, en chunks, y VERIFICA que lo que vuelve
    caiga adentro del rango que se pidió.

    Lo segundo no es paranoia: el 23/12/2026, estrenando un proyecto nuevo de
    Afip SDK, la API ignoró el filtro `fechaEmision` y devolvió siempre los
    mismos 2 comprobantes de ejemplo de 2023 —para los 10 clientes y para las
    dos pestañas—. Como el bot escribía lo que le daban, quedaron 40 filas
    falsas en el Sheet y 16 en la app.
    """
    all_comp = []
    descartados = 0
    sin_fecha_total = 0
    for chunk_start, chunk_end in date_chunks(fecha_desde, fecha_hasta, CHUNK_DAYS):
        crudos = fetch_with_retry(
            token, cuit, username, password,
            chunk_start.strftime("%d/%m/%Y"),
            chunk_end.strftime("%d/%m/%Y"),
            tipo
        )
        dentro, fuera, sin_fecha = filtrar_por_rango(crudos, chunk_start, chunk_end)
        if fuera:
            ejemplo = str(fuera[0].get("Fecha de Emisión", "?"))
            print(f"    ⚠ {len(fuera)} comprobante(s) FUERA del rango pedido "
                  f"(ej. {ejemplo}) → descartados")
            descartados += len(fuera)
        if sin_fecha:
            print(f"    ⚠ {len(sin_fecha)} comprobante(s) con fecha ilegible → se escriben igual")
            sin_fecha_total += len(sin_fecha)
        all_comp.extend(dentro)

    # Que TODO lo que vino esté fuera de rango no es un comprobante raro: es la
    # API contestando cualquier cosa. Se corta fuerte para que la corrida quede
    # roja y salga la alerta, en vez de escribir basura o —peor— no escribir
    # nada y parecer un día sin movimientos.
    if descartados and not all_comp:
        raise RuntimeError(
            f"Afip SDK devolvió {descartados} comprobante(s) y NINGUNO cae en el rango pedido "
            f"({fecha_desde:%d/%m/%Y} - {fecha_hasta:%d/%m/%Y}). No se escribió nada. "
            f"Suele significar que el proyecto está en modo demo o que el token es de otro proyecto."
        )
    return all_comp


# ─── Google Sheets ────────────────────────────────────────────────────────────

def get_or_create_worksheet(spreadsheet, sheet_name):
    try:
        return spreadsheet.worksheet(sheet_name)
    except gspread.exceptions.WorksheetNotFound:
        ws = spreadsheet.add_worksheet(title=sheet_name, rows=10000, cols=len(COLUMNS) + 2)
        print(f"  → Pestaña '{sheet_name}' creada")
        return ws


def escribir_timestamp(spreadsheet):
    """Escribe la fecha/hora de última actualización en 'Resumen IVA'!A13.

    Best-effort: si la pestaña no existe o falla la escritura, NO rompe el sync
    (se loguea y sigue). Escribe SOLO la celda A13; no toca nada más de esa
    pestaña. Hora en ART (UTC-3 fijo; Argentina no tiene horario de verano)."""
    ahora = datetime.now(timezone.utc) - timedelta(hours=3)
    ts = ahora.strftime("%d/%m/%Y %H:%M")
    ws = spreadsheet.worksheet("Resumen IVA")  # existente; no se crea
    ws.update_acell("A13", f"Última actualización: {ts} hs (ART)")
    print(f"  🕒 Timestamp escrito en 'Resumen IVA'!A13: {ts} hs (ART)")


def disparar_import_app():
    """Avisa a la app que importe, ni bien el bot terminó de escribir la Sheet.

    Así el import de la app corre SIEMPRE después del bot, sin depender de
    horarios (GitHub se atrasa sin aviso). La app lee la Sheet ya actualizada y
    trae lo nuevo. Best-effort: si la app no responde, se loguea y sigue; la red
    de seguridad es el cron tardío de Vercel. Requiere APP_URL y CRON_SECRET."""
    app_url     = os.environ.get("APP_URL", "").rstrip("/")
    cron_secret = os.environ.get("CRON_SECRET", "")
    if not app_url or not cron_secret:
        print("  ℹ️  APP_URL/CRON_SECRET no configurados; no se avisa a la app.")
        return
    url = f"{app_url}/api/comprobantes-arca/importar"
    try:
        resp = requests.post(
            url, headers={"Authorization": f"Bearer {cron_secret}"}, timeout=180
        )
        if resp.status_code == 200:
            print(f"  📲 Import de la app disparado OK.")
        else:
            print(f"  ⚠️  La app respondió {resp.status_code} al disparar el import.")
    except Exception as e:
        print(f"  ⚠️  No se pudo avisar a la app: {e}")


def write_header_if_needed(worksheet):
    if not worksheet.row_values(1):
        worksheet.append_row(COLUMNS, value_input_option="RAW")
        print("  → Cabecera escrita")


def apply_currency_format(spreadsheet, worksheet):
    try:
        col_indices = [i for i, c in enumerate(COLUMNS) if c in CURRENCY_FIELDS]
        reqs = [{
            "repeatCell": {
                "range": {
                    "sheetId": worksheet.id,
                    "startRowIndex": 1,
                    "startColumnIndex": col_idx,
                    "endColumnIndex": col_idx + 1,
                },
                "cell": {
                    "userEnteredFormat": {
                        "numberFormat": {"type": "NUMBER", "pattern": "#,##0.00"}
                    }
                },
                "fields": "userEnteredFormat.numberFormat",
            }
        } for col_idx in col_indices]
        if reqs:
            spreadsheet.batch_update({"requests": reqs})
    except Exception as e:
        print(f"  ⚠ Formato moneda: {e}")


KEY_FIELDS = ("Razón Social", "Tipo de Comprobante",
              "Punto de Venta", "Número Desde", "Nro. Doc. Emisor")


def _norm(v) -> str:
    """Normaliza ceros a la izquierda para que matcheen API y Sheet."""
    return str(v).strip().lstrip("0") or "0"


def build_key(razon_social, tipo, pv, numero, emisor) -> str:
    """Llave única del comprobante: Razón Social + Tipo + Punto de Venta +
    Número + CUIT emisor. NO usa CAE: el CAEA se comparte entre comprobantes
    distintos, así que deduplicar por CAE perdería facturas reales."""
    return "|".join([str(razon_social).strip(), str(tipo).strip(),
                     _norm(pv), _norm(numero), _norm(emisor)])


def get_existing_caes(worksheet) -> set:
    """Lee las llaves de dedup de todos los comprobantes existentes (una vez)."""
    all_values = worksheet.get_all_values()
    if len(all_values) < 2:
        return set()
    try:
        header = all_values[0]
        idx = {name: header.index(name) for name in KEY_FIELDS}
    except ValueError:
        return set()
    keys = set()
    for row in all_values[1:]:
        vals = [row[idx[n]] if len(row) > idx[n] else "" for n in KEY_FIELDS]
        keys.add(build_key(*vals))
    return keys


def append_rows_with_retry(worksheet, rows, max_retries=3):
    """Escribe filas en Sheets con reintentos ante fallos de cuota o red."""
    for attempt in range(1, max_retries + 1):
        try:
            worksheet.append_rows(rows, value_input_option="USER_ENTERED")
            return
        except Exception as e:
            if attempt == max_retries:
                raise
            wait = 15 * attempt
            print(f"    ⚠ Error Sheets (intento {attempt}/{max_retries}): {e}. Reintentando en {wait}s...")
            time.sleep(wait)


def append_comprobantes(worksheet, comprobantes, razon_social, existing_keys) -> tuple[int, set]:
    """
    Agrega comprobantes nuevos al sheet.
    Retorna (cantidad_agregada, keys_nuevas) para actualizar el set en memoria.
    """
    rows_to_add = []
    new_keys = set()

    for comp in comprobantes:
        key = build_key(
            razon_social, comp.get("Tipo de Comprobante", ""),
            comp.get("Punto de Venta", ""), comp.get("Número Desde", ""),
            comp.get("Nro. Doc. Emisor", ""),
        )
        if key in existing_keys:
            continue
        rows_to_add.append(format_row(comp, razon_social))
        new_keys.add(key)

    if not rows_to_add:
        return 0, new_keys

    BATCH_SIZE = 500
    total = 0
    for i in range(0, len(rows_to_add), BATCH_SIZE):
        batch = rows_to_add[i:i + BATCH_SIZE]
        append_rows_with_retry(worksheet, batch)
        total += len(batch)
        print(f"    → Batch {i//BATCH_SIZE + 1}: {len(batch)} filas escritas")
        if i + BATCH_SIZE < len(rows_to_add):
            time.sleep(2)

    return total, new_keys


# ─── Alerta por mail ──────────────────────────────────────────────────────────

def enviar_alerta_email(failed_clients, fecha_desde, fecha_hasta):
    """Avisa por mail cuando, tras el reintento del día, quedaron clientes sin
    actualizar. Usa Resend por SMTP (mismo proveedor que la app). No corta el
    flujo si el envío falla: solo loguea el problema."""
    api_key   = os.environ.get("RESEND_API_KEY")
    mail_to   = os.environ.get("MAIL_TO", "pomodoroconsulting@gmail.com")
    mail_from = os.environ.get("MAIL_FROM", "Arca-Sync <no-responder@pomodorogestion.com>")
    if not api_key:
        print("  ⚠ RESEND_API_KEY no configurado: no se envía alerta por mail.")
        return

    lineas  = "\n".join(
        f"  • {c['nombre']} (CUIT {c['cuit']}): {c['error']}" for c in failed_clients
    )
    periodo = f"{fecha_desde.strftime('%d/%m/%Y')} → {fecha_hasta.strftime('%d/%m/%Y')}"
    cuerpo  = (
        "El Arca-Sync corrió (incluido el reintento del día) y estos clientes "
        f"NO se pudieron actualizar:\n\n{lineas}\n\n"
        f"Período consultado: {periodo}\n\n"
        "Suele ser un error transitorio de ARCA / AFIP SDK (el mismo cliente anda "
        "otros días sin que cambies nada). Si se repite varios días seguidos, "
        "conviene revisar en AFIP que el servicio 'Mis Comprobantes' siga "
        "habilitado para ese CUIT.\n"
    )
    msg = EmailMessage()
    msg["Subject"] = f"⚠️ Arca-Sync: {len(failed_clients)} cliente(s) no se actualizaron"
    msg["From"]    = mail_from
    msg["To"]      = mail_to
    msg.set_content(cuerpo)

    try:
        with smtplib.SMTP_SSL("smtp.resend.com", 465, timeout=30) as smtp:
            smtp.login("resend", api_key)
            smtp.send_message(msg)
        print(f"  ✉ Alerta enviada a {mail_to}")
    except Exception as e:
        print(f"  ⚠ No se pudo enviar la alerta por mail: {e}")


# ─── Main ─────────────────────────────────────────────────────────────────────

def main():
    # Modo prueba: manda un mail de alerta de test y termina, sin correr el sync.
    # Se dispara desde Actions (workflow_dispatch) para verificar que el mail llega.
    if os.environ.get("PRUEBA_ALERTA", "").lower() == "true":
        print("🧪 Modo prueba: enviando mail de alerta de test.")
        enviar_alerta_email(
            [{"nombre": "PRUEBA — ignorar", "cuit": "—",
              "error": "Mail de prueba de la alerta del Arca-Sync (verificando entrega)."}],
            date.today() - timedelta(days=6), date.today() - timedelta(days=1),
        )
        return

    days_back   = int(os.environ.get("DAYS_BACK", "6"))
    fecha_hasta = date.today() - timedelta(days=1)
    fecha_desde = fecha_hasta - timedelta(days=days_back - 1)

    print(f"📅 Período: {fecha_desde.strftime('%d/%m/%Y')} → {fecha_hasta.strftime('%d/%m/%Y')}")
    print(f"   ({days_back} días, chunks de {CHUNK_DAYS})\n")

    afipsdk_token    = os.environ["AFIPSDK_TOKEN"]
    spreadsheet_id   = os.environ["SPREADSHEET_ID"]
    credentials_json = json.loads(os.environ["GOOGLE_CREDENTIALS"])
    clients          = json.loads(os.environ["CLIENTS_JSON"])

    # Reintento dirigido: si viene SOLO_CUITS (CUIT separados por coma), se
    # procesan SOLO esas entidades. Vacío/ausente = corrida completa (mañana o
    # manual). Así el reintento de la tarde reintenta únicamente lo que falló y no
    # vuelve a consumir automatizaciones de los clientes que ya funcionaron.
    raw_solo   = os.environ.get("SOLO_CUITS", "").strip()
    solo_cuits = {c.strip() for c in raw_solo.split(",") if c.strip()} if raw_solo else None
    if solo_cuits:
        print(f"🔁 Reintento dirigido: solo CUIT {sorted(solo_cuits)}\n")

    scopes = [
        "https://www.googleapis.com/auth/spreadsheets",
        "https://www.googleapis.com/auth/drive",
    ]
    creds       = Credentials.from_service_account_info(credentials_json, scopes=scopes)
    gc          = gspread.authorize(creds)
    spreadsheet = gc.open_by_key(spreadsheet_id)
    print(f"📊 Sheet conectado: '{spreadsheet.title}' (ID: {spreadsheet_id})")

    ws_rec = get_or_create_worksheet(spreadsheet, "Recibidos")
    ws_emi = get_or_create_worksheet(spreadsheet, "Emitidos")
    write_header_if_needed(ws_rec)
    write_header_if_needed(ws_emi)
    time.sleep(2)
    apply_currency_format(spreadsheet, ws_rec)
    apply_currency_format(spreadsheet, ws_emi)

    # Leer CAEs existentes UNA SOLA VEZ antes del loop (evita cuota de Sheets)
    print("📖 Leyendo comprobantes existentes en el Sheet...")
    existing_rec = get_existing_caes(ws_rec)
    existing_emi = get_existing_caes(ws_emi)
    print(f"   Recibidos existentes: {len(existing_rec)} | Emitidos existentes: {len(existing_emi)}\n")

    total_nuevos  = 0
    failed_clients = []

    for client in clients:
        username = client["username"]
        password = client["password"]
        entities = client.get("entities", [
            {"cuit": client.get("cuit", username), "nombre": client["nombre"]}
        ])

        # Reintento dirigido: quedarse solo con las entidades que fallaron.
        if solo_cuits is not None:
            entities = [e for e in entities if str(e["cuit"]).strip() in solo_cuits]
            if not entities:
                continue

        for entity in entities:
            cuit         = entity["cuit"]
            razon_social = entity["nombre"]

            print(f"━━━ {razon_social} ({cuit}) ━━━")

            try:
                # Recibidos
                print(f"  [Recibidos]")
                recibidos = fetch_chunked(
                    afipsdk_token, cuit, username, password,
                    fecha_desde, fecha_hasta, "R"
                )
                nuevos_rec, new_keys_rec = append_comprobantes(
                    ws_rec, recibidos, razon_social, existing_rec
                )
                existing_rec.update(new_keys_rec)  # actualizar en memoria
                total_nuevos += nuevos_rec
                print(f"  → {nuevos_rec} recibido(s) nuevo(s)")

                time.sleep(2)

                # Emitidos
                print(f"  [Emitidos]")
                emitidos = fetch_chunked(
                    afipsdk_token, cuit, username, password,
                    fecha_desde, fecha_hasta, "E"
                )
                nuevos_emi, new_keys_emi = append_comprobantes(
                    ws_emi, emitidos, razon_social, existing_emi
                )
                existing_emi.update(new_keys_emi)  # actualizar en memoria
                total_nuevos += nuevos_emi
                print(f"  → {nuevos_emi} emitido(s) nuevo(s)")

            except Exception as e:
                print(f"  ❌ Error: {e}")
                failed_clients.append({"nombre": razon_social, "cuit": cuit, "error": str(e)})

            print()

    print(f"✅ Listo. Total nuevos: {total_nuevos}")

    # Persistir qué CUIT fallaron, para que el reintento de la tarde corra SOLO
    # esos (y no los 9 clientes de nuevo). Se escribe siempre: si no falló nadie
    # queda [] y el reintento ni siquiera corre. El workflow lo sube como artifact
    # y la corrida de la tarde lo lee. Best-effort: no debe romper el sync.
    try:
        cuits_fallidos = [c["cuit"] for c in failed_clients]
        with open("fallidos.json", "w", encoding="utf-8") as f:
            json.dump(cuits_fallidos, f)
        print(f"  💾 fallidos.json escrito: {cuits_fallidos}")
    except Exception as e:
        print(f"  ⚠️  No se pudo escribir fallidos.json: {e}")

    # Timestamp de última actualización en 'Resumen IVA'!A13. Best-effort:
    # nunca debe romper el sync. Se escribe siempre (aunque un cliente haya
    # fallado): la Sheet igual se actualizó con lo que sí funcionó.
    try:
        escribir_timestamp(spreadsheet)
    except Exception as e:
        print(f"  ⚠️  No se pudo escribir el timestamp: {e}")

    # Ni bien el bot terminó de escribir la Sheet, le avisa a la app para que
    # importe. Se hace ANTES del posible exit(1) por cliente fallido: los demás
    # clientes sí se escribieron y la app tiene que traerlos igual.
    disparar_import_app()

    if failed_clients:
        nombres = ", ".join(c["nombre"] for c in failed_clients)
        print(f"\n❌ Clientes con error ({len(failed_clients)}): {nombres}")
        # Aviso por mail SOLO en el reintento de la tarde (2do intento del día):
        # así un error transitorio que se arregla a la tarde no dispara alerta.
        # La corrida de la mañana igual sale con exit(1) para que se dispare el
        # reintento; el mail se manda recién si el reintento TAMBIÉN falló.
        es_reintento = os.environ.get("ES_REINTENTO", "").lower() == "true"
        if es_reintento:
            enviar_alerta_email(failed_clients, fecha_desde, fecha_hasta)
        else:
            print("  (Corrida de la mañana: no se envía mail; se reintenta más tarde.)")
        sys.exit(1)  # marca el job como fallido → dispara el reintento de la tarde


if __name__ == "__main__":
    main()
